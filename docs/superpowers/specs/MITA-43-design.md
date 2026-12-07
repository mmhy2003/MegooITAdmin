# MITA-43 design: the Secrets page and its write-only API

## Goal

An Owner, and an Admin who holds the new Manage secrets switch in a group, can create a secret, rotate its value,
delete it, choose the servers it is allowed on and read its usage log, all from the Secrets page. A value goes in
once and never comes back: no API response, audit event, log line or screen holds it.

Mockup v1 ("Secrets page: list and dialogs") is the picture of this design. It was accepted as drawn, so the parts it
marked "assumed" are decisions now and are listed under Decisions.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Secret** | A record with a name, a type and one value, which agents name and never see (MITA-40). | credential |
| **Value** | The secret's content in clear, as bytes (MITA-40). | plaintext, payload |
| **Group secret** | A secret that belongs to one server group (MITA-40). | scoped secret |
| **Platform secret** | A secret that belongs to no group and can be allowed on any server (MITA-40). | global secret |
| **Manage secrets** | The ninth switch of a group role. Its holder manages that group's secrets. | secrets grant, secrets permission |
| **Switch** | One yes-or-no permission of a person's role in a group (`role_grants`). | grant (kept for the table's name only) |
| **Allowed on** | A secret may be used on a server only when a `secret_grants` row says so. | permission, ACL |
| **Rotate** | Replace a secret's value with a new one. The old value is gone at once. | update the value, renew |
| **Write-only** | A value can be stored and replaced, never read back. | hidden, masked |
| **Use** | One time the executor opened a value for a command: one `secret_usage` row. | access, read |
| **Usage log** | The uses of one secret, newest first. | history, audit (the audit log is another thing) |
| **Reserved name** | An environment variable name the shell or the loader acts on, such as `PATH`. | forbidden name |

## Decisions

No decision here is locked: each can be changed later without touching a stored secret.

The person's answers:

- **Platform secrets are for Owners only.** Only an Owner sees, creates and changes them. A group's Admin sees only
  the secrets of the groups where they hold Manage secrets.
- **Existing Admin roles get Manage secrets at the upgrade.** The migration turns it on for every Admin role.
- **"Allowed on" means servers in this task.** Tool rows of `secret_grants` are neither shown nor touched. Tools come
  with the gateway (Phase 4), jobs and playbooks with Phase 7.
- **A secret's name and type are fixed after creation,** like its group. Description, environment variable name and
  rotation date stay editable. A wrong name means delete and create again.
- **Reserved names are refused** as an environment variable name when a secret is saved.
- **One page, a dialog per action.** Each row has a menu: Edit, Rotate value, Allowed servers, Usage log, Delete.
- Accepted with mockup v1:
  - The value is typed once in one masked field, with no confirm field and no show button. For an SSH key the field
    is a multi-line box.
  - The New secret dialog holds the server checklist, so one save gives a usable secret.
  - The Rotate value dialog also sets the next rotation date: a date, or none.
  - The list shows "Rotation due" when the rotation date is today or earlier, and "Due in N days" in the 14 days
    before it. Nothing is sent: no alert, no notification.
  - The list has a "Last used" column.
  - The usage log shows when, the server and the tool. The command and who approved it stay in the audit log.
  - Delete asks once, without typing the name. It removes the usage log with the secret.
  - A person without access sees a card that says who can use the page.

My choices:

- **Manage secrets is for Admins only,** like Manage playbooks: an Operator can never hold it, and the database
  refuses it (PRD §14.1).
- **An Auditor does not open the Secrets page.** `Access.allows` gives an Auditor no switch, and the task puts the
  usage log behind Manage secrets. The Auditor reads the secret events in the audit log.
- **The database enforces "fixed".** The migration takes away the API role's right to update `secrets.name` and
  `secrets.type`, as MITA-40 did for the group.
- **A value is 8 bytes to 64 KiB of UTF-8 text without a NUL character,** counted as the redactor counts it (without
  surrounding ASCII whitespace). The executor refuses to inject anything shorter or with a NUL, so such a secret
  could never be used. The value is stored exactly as sent: nothing is trimmed.
- **The allowed servers are saved as one whole set** (`PUT`), with one audit event that names the servers before and
  after.
- **A moved or deleted server's lost access is audited.** The inventory code removes the affected `secret_grants`
  rows itself and records `secret.grants_changed` for each secret, before the move or the deletion. MITA-40's
  trigger stays as the backstop.
- **A group that still has secrets cannot be deleted:** 409 `group_has_secrets`, like `group_has_servers`.
- **The list is filtered in the browser.** One request returns every secret the person manages.
- **The 422 answer never repeats what was sent.** The route class the desktop accounts use for this moves to a shared
  module and serves the secrets routes too.
- **The sidebar keeps the Secrets item for everyone,** as every other item: no item is hidden by role today.

## Verified facts

From the repository:

- The Secrets page is a placeholder (`frontend/src/app/(app)/secrets/page.tsx`), and `navigation.ts` already has its
  entry with the `KeyRound` icon (`frontend/src/lib/navigation.ts`).
- The five vault tables exist: `secrets`, `secret_values`, `secret_grants`, `secret_usage`, `vault_keys`
  (`backend/app/vault/models.py`, `backend/migrations/versions/0020_vault.py`).
- The API role may select, insert and delete `secrets`, and update `name`, `description`, `type`, `env_var`,
  `rotate_by`, `value_set_at` and `updated_at`. It may insert `secret_values` and update its three sealed columns,
  but select only `secret_id`. It may select, insert and delete `secret_grants`, and only select `secret_usage`
  (`0020_vault.py`). So the API can store and replace a value and cannot read one.
- `DatabaseSecretBackend(session).put(secret_id, SecretValue)` seals a value to the registered public half in the
  caller's transaction, and raises `NoMasterKey` when the executor has not registered one
  (`backend/app/vault/backend.py`).
- The executor writes one `secret_usage` row per secret, with the server's ID, its name and the tool, before it opens
  a value. It checks only server rows of `secret_grants` (`backend/app/executor/service.py`).
- The redactor needs 8 bytes, counted without surrounding ASCII whitespace (`MIN_VALUE_SIZE` in
  `backend/app/vault/redactor.py`). A value is at most 64 KiB (`MAX_VALUE_SIZE` in `backend/app/vault/crypto.py`).
- A group role has eight switches, as an enum, eight boolean columns and a check that keeps Manage playbooks from an
  Operator (`backend/app/access/permissions.py`, `backend/app/access/models.py`,
  `0005_roles_and_grants.py`). The eighth was added by `0019_manage_services.py`. `/api/auth/me` returns the
  person's platform role and their group roles with every switch (`backend/app/auth/schemas.py`).
- A guard carries an `access_requirement` attribute, and the permission-coverage suite fails for a route that has
  none and is not pinned (`backend/app/access/deps.py`, `backend/tests/security/test_permission_coverage.py`).
- A state-changing route declares its audit actions with `audited(...)`, and answers 500 when none was recorded
  (`backend/app/audit/http.py`). `changes()` redacts any field whose name contains `password`, `secret` or `token`
  (`backend/app/audit/events.py`).
- `_NoInputRoute` removes the refused input from a 422, so a password never comes back in a response
  (`backend/app/desktop/router.py`).
- `delete_group` refuses a group with servers with 409 `group_has_servers`, and maps the foreign key with
  `flush_refusing` (`backend/app/inventory/service.py`). `secrets.server_group_id` has no cascade, so a group with
  secrets cannot be deleted in the database either.
- `update_server` moves a server, and `delete_server` collects the events of the alert rules that go with it through
  `delete_rules_of` (`backend/app/inventory/servers.py`). That is the pattern for the lost secret access.
- Frontend: pages are client components that call `apiFetch`, turn an error code into a sentence with `messageFor`,
  and refresh with `useRefresh` while no dialog is open (`frontend/src/lib/api.ts`, `frontend/src/lib/auth/messages.ts`,
  `frontend/src/components/servers/servers-page.tsx`). Each delete dialog is its own small file and asks once
  (`frontend/src/components/settings/delete-group-dialog.tsx`). The channel dialog shows a saved secret as an empty
  masked field (`frontend/src/components/settings/channel-dialog.tsx`). The sessions list pages with `has_more` and a
  "More" button (`frontend/src/components/audit/sessions-list.tsx`). The switches are listed in
  `frontend/src/lib/access.ts` and drawn by `frontend/src/components/settings/access-form.tsx`.
- The kit has no tabs, toast, textarea or date picker component; a date is a native `<input type="date">`
  (`frontend/src/components/ui`).

From the PRD (rev 6): §10.1 values are write-only in the API and the UI. §10.2 a record holds the name, the type, the
environment variable name, what may use it, a rotation date and a usage log. §14.1 Admins manage secrets for assigned
groups, and Operators cannot. §14.3 the audit log records created, rotated, deleted and grants changed, never the
value. §15.1 the Secrets page is "write-only secret management and usage log".

From earlier designs: MITA-40 left this task the `manage_secrets` switch, the page and the refusal for a group with
secrets, and said this task removes a moved server's grants with an event. MITA-42 left it the refusal of dangerous
environment variable names.

## Architecture

**Backend.** The API side of the vault joins `backend/app/vault/`, next to the storage it already holds.

| Unit | Purpose |
|---|---|
| `vault/schemas.py` | The request and response bodies. No response model has a field for the value. |
| `vault/actions.py` | The five audit action names. |
| `vault/env_names.py` | Pure: the reserved names and `is_reserved(name)`. |
| `vault/deps.py` | The scope of a request: the group of the path's secret, or of the new secret in the body; none for a platform secret. A secret that does not exist answers 404. |
| `vault/secrets.py` | What the routes do, between them and the tables: list, create, change, rotate, set the allowed servers, read the usage log, delete. Each change records its event last, in the same transaction. |
| `vault/server_grants.py` | `release_server(db, request, user, server, *, group_secrets_only)`: removes the server's rows and returns one `secret.grants_changed` event per secret. Called by the inventory code. |
| `vault/router.py` | The routes under `/api/secrets`, included in `app/main.py`. |
| `access/deps.py` (changed) | `require_secret_manager(scope=...)`, with `access_requirement = "manage_secrets"`. |
| `core/routes.py` (new) | `NoInputRoute`, moved from `desktop/router.py`, which imports it from here. |

`require_secret_manager` takes the request's scope:

- a group: the person must see the group (else 404) and hold Manage secrets in it (else 403);
- no group (a platform secret): the person must be an Owner. Anyone else gets 404 for an existing secret, since they
  do not see it, and 403 when they try to create one.

Each refusal writes `access.denied`, as every guard does.

**Existing backend files touched:** `access/permissions.py` (the ninth switch; an Operator may not hold it),
`access/models.py` (the column and its check), `users/schemas.py` (`GrantIn`), `inventory/service.py`
(`group_has_secrets`), `inventory/servers.py` (the move and the deletion call `release_server`), `app/main.py`,
`desktop/router.py`, and the docstrings that say "eight".

**Frontend.**

| Unit | Purpose |
|---|---|
| `lib/secrets.ts` | The types, the calls, the type labels and `rotationState(rotateBy, today)`. |
| `components/secrets/secrets-page.tsx` | The list card, the group filter, the row menu, the no-access card. Reads `/auth/me`, `/secrets`, `/server-groups` and `/servers`. |
| `components/secrets/secret-dialog.tsx` | New secret and Edit. |
| `components/secrets/rotate-dialog.tsx` | Rotate value. |
| `components/secrets/allowed-servers-dialog.tsx` | The allowed servers. |
| `components/secrets/server-checklist.tsx` | The checklist both dialogs share: a filter, the servers, grouped by group for a platform secret. |
| `components/secrets/usage-dialog.tsx` | The usage log, with "More". |
| `components/secrets/delete-secret-dialog.tsx` | The confirmation. |

**Existing frontend files touched:** `app/(app)/secrets/page.tsx` (renders the page), `lib/access.ts` (the ninth
switch, labelled "Manage secrets", which an Operator cannot hold), `components/settings/access-form.tsx` (the ninth
checkbox and its note), `components/profile/profile-page.tsx` (it lists the switches), and `lib/auth/messages.ts`
(the new error codes, `group_has_secrets` included).

**Who may do what on the page.** The page takes it from `/auth/me`: an Owner manages every group and the platform; a
person manages the groups where their role has Manage secrets; anyone else gets the no-access card. The Group field
of New secret offers exactly those groups, and "Platform (no group)" for an Owner.

**The value's path.** The dialog sends the value once, in the JSON body. The backend wraps it in `SecretValue`, seals
it with `DatabaseSecretBackend.put` and drops it. The dialog's form is remounted each time it opens, so the browser
keeps nothing after a save or a cancel. The fields use `autoComplete="new-password"` (the multi-line box:
`autoComplete="off"`, no spell check).

## Data and interfaces

**Migration `0022_manage_secrets.py`.**

- `role_grants.manage_secrets`: boolean, not null, default false. Then `UPDATE role_grants SET manage_secrets = true
  WHERE role = 'admin'`.
- Check `role_grants_manage_secrets_check`: `role = 'admin' OR NOT manage_secrets`.
- `REVOKE UPDATE (name, type) ON secrets FROM megooitadmin_api`.
- `downgrade` grants the two columns back and drops the check and the column.

No new table, so no new table grant. `API_COLUMN_GRANTS` in `tests/security/test_db_privileges.py` loses the two
columns.

**Routes.** All under `/api/secrets`, all for a signed-in person. Every body and answer is JSON.

| Route | Guard | Does | Audit action |
|---|---|---|---|
| `GET /api/secrets` | none: the list filters itself (pinned in `ANY_SIGNED_IN`) | The secrets the person manages, by name | — |
| `POST /api/secrets` | `manage_secrets`, scope from the body | Creates the secret, seals its value, allows it on the servers sent. 201 | `secret.created` |
| `PATCH /api/secrets/{secret_id}` | `manage_secrets` | Changes description, environment variable name, rotation date | `secret.changed` |
| `PUT /api/secrets/{secret_id}/value` | `manage_secrets` | Rotates: seals the new value, sets `value_set_at` and the rotation date | `secret.rotated` |
| `PUT /api/secrets/{secret_id}/servers` | `manage_secrets` | Sets the whole set of allowed servers | `secret.grants_changed` |
| `GET /api/secrets/{secret_id}/usage?page=N` | `manage_secrets` | One page of the usage log, newest first, 50 rows | — |
| `DELETE /api/secrets/{secret_id}` | `manage_secrets` | Deletes the secret, its value, its rows and its usage log. 204 | `secret.deleted` |

`SecretIn` (create):

| Field | Type | Notes |
|---|---|---|
| `name` | text | `^[A-Za-z0-9_.-]{1,64}$`; unique on the platform without regard to case |
| `group_id` | uuid or null | Null: a platform secret |
| `type` | text | `ssh_key`, `password`, `api_token`, `database_credential` |
| `description` | text or null | At most 500 characters |
| `env_var` | text or null | `^[A-Za-z_][A-Za-z0-9_]{0,63}$`, and not a reserved name |
| `rotate_by` | date or null | |
| `value` | text | 8 bytes to 64 KiB as UTF-8, no NUL; held as a pydantic `SecretStr` |
| `server_ids` | list of uuid | Default empty; each a server the person sees, of the secret's group for a group secret |

`SecretPatch`: `description`, `env_var`, `rotate_by`, each optional. `ValueIn` (rotate): `value`, and `rotate_by`
(required, a date or null). `ServersIn`: `server_ids`.

`SecretOut` (every answer that returns a secret): `id`, `name`, `group_id`, `group_name`, `type`, `description`,
`env_var`, `rotate_by`, `value_set_at`, `created_at`, `updated_at`, `server_ids`, `last_used_at`. Nothing about the
value: no length, no hint, no fingerprint.

Usage page: `{items: [{id, used_at, server_id, server_name, tool}], has_more}`. `server_id` is null for a server that
was removed; its name stays.

**Reserved names** (`vault/env_names.py`), matched without regard to case:

- exact: `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `PWD`, `OLDPWD`, `IFS`, `ENV`, `CDPATH`, `TMPDIR`, `TERM`, `TZ`,
  `LANG`, `LANGUAGE`, `HOSTNAME`, `MAIL`, `EDITOR`, `VISUAL`, `PAGER`, `PS1`, `PS2`, `PS4`, `PROMPT_COMMAND`,
  `SHELLOPTS`, `GLOBIGNORE`, `UID`, `EUID`, `PPID`, `GROUPS`, `RANDOM`, `SECONDS`, `LINENO`, `FUNCNAME`, `_`,
  `PYTHONPATH`, `PYTHONHOME`, `PYTHONSTARTUP`, `PERL5LIB`, `PERL5OPT`, `RUBYLIB`, `RUBYOPT`, `NODE_OPTIONS`,
  `NODE_PATH`, `JAVA_TOOL_OPTIONS`, `_JAVA_OPTIONS`;
- prefixes: `LD_`, `DYLD_`, `LC_`, `BASH`, `HIST`, `SSH_`, `SUDO_`, `GIT_`.

**Audit.** The actor is the person. The target is the secret (`type: "secret"`, its ID and name). A group secret's
events carry `server_group_id` in the context, as server events do.

| Action | Change | Detail |
|---|---|---|
| `secret.created` | From nothing to `name`, `group` (its name, or null), `type`, `description`, `env_var`, `rotate_by`, `servers` (names) | — |
| `secret.changed` | The fields that differ | — |
| `secret.rotated` | `value: {before: "[redacted]", after: "[redacted]"}`, and `rotate_by` when it differs | — |
| `secret.grants_changed` | `servers: {before: [names], after: [names]}` | `added` and `removed` (server IDs); `reason`: `server_moved` or `server_deleted` when the inventory code caused it |
| `secret.deleted` | From every field and `servers` to nothing | `uses` (the number of rows in its usage log) and `last_used_at` |

No event holds the value, its length or anything computed from it.

**Changed interfaces.** `GrantIn` and `GrantOut` gain `manage_secrets`, so `/api/users`, the invite routes and
`/api/auth/me` carry it. `DELETE /api/server-groups/{group_id}` can answer 409 `group_has_secrets`.

## Error handling and edge cases

| Case | Answer |
|---|---|
| The name exists, in any group, without regard to case | 409 `secret_name_taken` |
| A reserved environment variable name | 422 `env_var_reserved` |
| A value under 8 bytes, over 64 KiB or with a NUL | 422, with the field and the reason and never the input |
| The group does not exist | 422 `unknown_group` |
| A server that does not exist or that the person does not see | 422 `unknown_server` |
| A group secret and a server of another group | 422 `server_not_in_group` (checked first; the trigger's error is mapped to the same answer) |
| No master key is registered yet (the executor never started) | 503 `vault_not_ready`; nothing is stored |
| Nothing differs in an edit or in the set of servers | 409 `no_change` |
| The secret was deleted meanwhile | 404 `not_found`; the page reloads its list |
| The person lost the switch meanwhile | 403 `forbidden`, with `access.denied` |
| A group with secrets is deleted | 409 `group_has_secrets` |

- **Create is one transaction:** the row, the sealed value, the allowed servers and the event. If the seal or the
  event fails, nothing remains.
- **Rotate** locks the secret's row, so two rotations cannot interleave. Each makes a new data key. Typing the same
  value again is still recorded as a rotation: the API cannot compare.
- **Whitespace:** a value is stored as sent. A single-line field cannot hold a line break; the multi-line box keeps
  them, which an SSH key needs.
- **The environment variable name is removed** from a secret: the executor refuses it with `secret_not_exportable`
  until it has one again.
- **Two secrets may share an environment variable name.** The executor refuses only an execution that asks for both.
- **A Windows server** is listed in the checklist like any other. The executor refuses to run there
  (`not_an_ssh_server`).
- **A moved server** loses its old group's secrets and keeps its platform secrets. **A deleted server** loses all of
  them. Both write `secret.grants_changed` per secret. The usage log keeps the server's name.
- **A deleted secret** takes its usage log with it. The `secret.deleted` event keeps how often and when it was last
  used, and the executor's `execution.started` events still name it.
- **An Auditor,** and anyone without the switch, gets an empty list from the API and the no-access card on the page.
- **The usage log grows while it is read:** a row already shown is not shown twice when "More" loads the next page.
- **The list refreshes** every 15 seconds while no dialog is open, as the servers list does.

## Testing

Tests first, as `AGENTS.md` asks. Backend against the `test` set; frontend with vitest.

- **`tests/vault/test_env_names.py`** (pure): each exact name and prefix is refused in any case; ordinary names pass.
- **`tests/vault/test_secret_routes.py`:** each route's happy path and each row of the table above; the exact audit
  event of each change; `SecretOut`'s fields; an Owner, an Admin with the switch, an Admin without it, an Operator,
  an Auditor and a person of another group, for group and platform secrets; the list holds only what the person
  manages; the usage pages and `has_more`; create leaves nothing behind when no master key is registered.
- **`tests/inventory`** (additions): deleting a group with secrets answers 409; a move records
  `secret.grants_changed` for the old group's secrets only, and a deletion for every secret.
- **`tests/access` and `tests/users`** (additions): the ninth switch in `load_access`, in `GrantIn` and in the grant
  events; an Operator with it is refused by the schema and by the database.
- **`tests/security/test_secret_api.py`**, a new suite of `make test-security`, which holds the task's "done when":
  - a canary value goes through every route, the refusals included (too long, too short, a NUL, a taken name, no
    master key, a wrong body). The canary, plain, base64, hex, URL-encoded and JSON-escaped, is in no response body
    or header, no `audit_log` row, no log record and no column of any table read as the owner;
  - no response model of the secrets routes has a `value` field, read from the app's OpenAPI schema;
  - end to end: a secret created through the API and allowed on the fake server is injected by the executor, the
    output comes back redacted, and the use appears in `GET …/usage`;
  - the API role cannot update `secrets.name`, `secrets.type` or `secrets.server_group_id`.
- **`tests/security/test_permission_coverage.py`:** the six guarded routes require `manage_secrets`;
  `GET /api/secrets` is pinned. **`test_audit_coverage.py`:** the five actions. **`test_db_privileges.py`:** the
  column grants. **`test_access_events.py`:** a refusal on a platform secret.
- **`tests/test_migrations.py`:** `0022` down and up; existing Admin rows have the switch, Operator rows do not.
- **Frontend:** `lib/__tests__/secrets.test.ts` (`rotationState` at the edges: today, 14 and 15 days);
  `components/secrets/__tests__/` for the page (list, filter, menu, no access, Owner and Admin), and each dialog
  (what it sends, each error's sentence, the value field empty on reopen, name, group and type read-only in Edit, the
  multi-line box for an SSH key, "More"); the changed tests of `access.ts`, `access-form`, `profile-page`,
  `messages` and their fixtures. `tsc` and `eslint` on the changed files.
- `AGENTS.md` names the new suite. The full backend suite, the image set, the stack set and `make test-security` run
  once, on the plan's last step.

## Risks

- **The value is in clear on its way in.** The browser, Caddy and the API process hold it until it is sealed, and
  Python cannot wipe memory. Someone who controls the API while a value is saved can take that value, never a stored
  one.
- **An error path that repeats the value.** A 422, an exception message or a log line could carry it. The shared
  route class closes the 422; the canary test walks every refusal and would show another.
- **A name tells that it exists.** `secret_name_taken` tells an Admin of one group that the name is used elsewhere,
  a platform secret included. It follows from MITA-40's platform-wide names.
- **Existing Admins gain a power at the upgrade.** The release note must say so, so an Owner can untick it.
- **Manage secrets lets a person replace a value that approved commands use.** That is what rotate is. The event
  names the person.
- **The reserved list is incomplete.** A name it misses could still change how a command runs. The approving admin
  sees the secret's name on the approval card (Phase 4).
- **A move takes access away without a warning.** The events record it, but the person who moves a server is not
  told that secrets stop working there.
- **A password manager may offer to save the value.** The autocomplete attributes ask it not to; browsers may ignore
  them.
- **Deleting a secret deletes its usage log.** Only the count and the last use remain, in the event.

## Deferred

- **Tool rows of "allowed on".** Reopens with the gateway (Phase 4), which gives tools their names and meaning.
- **Jobs and playbooks under "allowed on".** Reopens when those tables exist (Phase 7).
- **Linking a use to its execution, its command and who approved it.** Reopens with the `executions` table (Phase 4).
- **A notification when a rotation is due.** Reopens if admins miss the dates.
- **A warning in the server dialog before a move** that removes secrets. Reopens if the silent loss confuses people.
- **Group Admins seeing the platform secrets allowed on their servers.** Reopens if Admins ask where a name comes
  from.
- **Renaming a secret.** Reopens if delete-and-create proves painful; it needs the column right back.
- **Uploading a key file, and generating a value.** Reopens with the task that moves the platform's SSH key into the
  vault.
- **Secrets in the search index** (PRD §3.11), **the `list_secrets` agent tool** (§7.1), **the scan of chat and
  playbook inputs** (§10.5) and **the "first use on a server" highlight** (§14.4). Each reopens with its own feature.

## Open threads

- **The PRD's wording.** §14.1 lists the separate switches without Manage secrets, while §3.11 names a "Manage
  secrets grant". §10.2 lists tools, jobs and playbooks, which this task does not edit. The PRD should be revised.

## Out of scope

The executor and how a value is injected; the vault's storage and its master key; tool, job and playbook rows; the
gateway and any agent tool; the audit page's timeline; search; alerts and notifications for rotation; any change to
how the SSH key, the desktop passwords or the notification secrets are stored.
