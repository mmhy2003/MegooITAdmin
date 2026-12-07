# MITA-43 plan: the Secrets page and its write-only API

## Goal

An Owner, and an Admin who holds the new Manage secrets switch in a group, create, rotate, delete and allow secrets on servers and read their usage log from the Secrets page; no API response, event, log line or screen ever holds a value.

## Architecture

A ninth group-role switch (`manage_secrets`, Admins only) guards a new `/api/secrets` router in `backend/app/vault/`. A new guard `require_secret_manager` reads a `SecretScope` (the group of the path's secret or of the body's new secret, or none for a platform secret). Platform secrets are for Owners only. The service seals values with the existing `DatabaseSecretBackend.put` and records one audit event per change, last, in the same transaction. The inventory code releases a moved or deleted server's `secret_grants` rows itself, with events. The frontend replaces the placeholder Secrets page with one list card and one dialog per action.

## Conventions every step follows

- Backend commands run from `backend/`. Frontend commands run from `frontend/`.
- Backend tests: `megoocolab-runner services run test -- uv run pytest <files>`. The backend has no linter.
- Frontend checks: `npx vitest run <files>`, `npx tsc --noEmit`, `npx eslint <changed files>`.
- Write the test first, run it and watch it fail, then implement it and run it again.
- Commit subject: `type(area): plain sentence`. The body says why. It ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- A state-changing service function records its events with `record()` **last**, after every flush (it holds the audit chain lock until the commit).
- Events are built with `app.auth.service.auth_event(request, action, actor_of(user), mfa=True, target=..., change=..., detail=..., context=...)`.
- The target is `Target(type="secret", id=str(secret.id), name=secret.name)`. The context is `{"server_group_id": str(group_id)}` for a group secret and `{}` for a platform secret.
- Dates in audit JSON are ISO strings (`date.isoformat()`), or `None`. Server names are sorted lists.

## File map

**Backend: new**

| File | Responsibility |
|---|---|
| `backend/migrations/versions/0022_manage_secrets.py` | The column, the check, Admins on, the revoke of `UPDATE (name, type)` |
| `backend/app/core/routes.py` | `NoInputRoute` (moved from `desktop/router.py`) |
| `backend/app/vault/env_names.py` | `RESERVED`, `RESERVED_PREFIXES`, `is_reserved(name)` |
| `backend/app/vault/actions.py` | `SECRET_CREATED`, `SECRET_CHANGED`, `SECRET_ROTATED`, `SECRET_GRANTS_CHANGED`, `SECRET_DELETED` |
| `backend/app/vault/schemas.py` | `SecretIn`, `SecretPatch`, `ValueIn`, `ServersIn`, `SecretOut`, `UseOut`, `UsagePageOut` |
| `backend/app/vault/deps.py` | `secret_in`, `scope_of_secret`, `scope_of_new_secret` |
| `backend/app/vault/secrets.py` | `list_secrets`, `create_secret`, `update_secret`, `rotate_secret`, `set_servers`, `usage_page`, `delete_secret` |
| `backend/app/vault/server_grants.py` | `release_server(...)` |
| `backend/app/vault/router.py` | The 7 routes under `/secrets` |
| `backend/tests/vault/test_env_names.py`, `test_secret_schemas.py`, `test_secret_guard.py`, `test_secret_routes.py`, `test_secret_servers_usage.py`, `test_secret_delete.py`; `backend/tests/inventory/test_server_secret_grants.py`; `backend/tests/security/test_secret_api.py`; `backend/tests/secrets_helpers.py` | Tests |

**Backend: changed**

- `app/access/permissions.py`, `app/access/models.py`, `app/users/schemas.py`: the ninth switch, and docstrings that say "eight".
- `app/access/deps.py`: `SecretScope` and `require_secret_manager`.
- `app/desktop/router.py`: imports `NoInputRoute`.
- `app/main.py`: includes the secrets router.
- `app/inventory/service.py`: `group_has_secrets`.
- `app/inventory/servers.py`: move and delete call `release_server`.
- Tests:
  - `tests/test_migrations.py`
  - `tests/security/test_db_privileges.py`, `test_permission_coverage.py`, `test_audit_coverage.py`, `test_access_events.py`
  - `tests/access/test_permissions.py`
  - `tests/auth/test_me_access.py`
  - `tests/users/test_set_access.py`, `test_users_invite.py`
  - `tests/inventory/test_group_delete.py`
- `AGENTS.md`.

**Frontend: new**

| File | Responsibility |
|---|---|
| `src/lib/secrets.ts` | Types, calls, `TYPE_LABELS`, `rotationState`, `todayOf`, `formatDay`, `valueProblem`, `secretScopes`, `valueRefused` |
| `src/components/secrets/secrets-page.tsx` | List card, group filter, row menu, no-access card, refresh |
| `src/components/secrets/secret-dialog.tsx` | New secret and Edit |
| `src/components/secrets/rotate-dialog.tsx` | Rotate value |
| `src/components/secrets/allowed-servers-dialog.tsx` | Allowed servers |
| `src/components/secrets/server-checklist.tsx` | The shared checklist |
| `src/components/secrets/usage-dialog.tsx` | Usage log with "More" |
| `src/components/secrets/delete-secret-dialog.tsx` | Confirmation |
| `src/lib/__tests__/secrets.test.ts`, `src/components/secrets/__tests__/*.test.tsx` | Tests |

**Frontend: changed**

- `src/app/(app)/secrets/page.tsx`
- `src/lib/access.ts`
- `src/components/settings/access-form.tsx`
- `src/lib/auth/messages.ts`
- Tests and fixtures:
  - `src/lib/__tests__/access.test.ts`
  - `src/components/settings/__tests__/access-form.test.tsx`, `invite-dialog.test.tsx`
  - `src/components/profile/__tests__/profile-page.test.tsx`
  - `src/lib/auth/__tests__/messages.test.ts`

## Reference code

### A. Migration `0022_manage_secrets.py`

```python
"""manage secrets: the ninth switch of a group role, and a secret's name and type fixed

Revision ID: 0022
Revises: 0021
"""
from collections.abc import Sequence
import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

API = "megooitadmin_api"


def upgrade() -> None:
    op.add_column("role_grants", sa.Column("manage_secrets", sa.Boolean(), server_default=sa.text("false"), nullable=False))
    # PRD §14.1: Admins manage secrets for their groups, so every Admin role holds it after the upgrade.
    op.execute("UPDATE role_grants SET manage_secrets = true WHERE role = 'admin'")
    # An Operator never manages secrets.
    op.create_check_constraint("role_grants_manage_secrets_check", "role_grants", "role = 'admin' OR NOT manage_secrets")
    # A secret's name and type are fixed after creation, as its group is.
    op.execute(f"REVOKE UPDATE (name, type) ON secrets FROM {API}")


def downgrade() -> None:
    op.execute(f"GRANT UPDATE (name, type) ON secrets TO {API}")
    op.drop_constraint("role_grants_manage_secrets_check", "role_grants", type_="check")
    op.drop_column("role_grants", "manage_secrets")
```

In `access/models.py`: add `CheckConstraint("role = 'admin' OR NOT manage_secrets", name="role_grants_manage_secrets_check")` next to the playbooks check, and `manage_secrets: Mapped[bool] = _switch()` after `manage_playbooks`.

### B. The ninth switch

`permissions.py`: `MANAGE_SECRETS = "manage_secrets"` is the last member of `Permission`. `ALLOWED[GroupRole.OPERATOR] = ALL_PERMISSIONS - {Permission.MANAGE_PLAYBOOKS, Permission.MANAGE_SECRETS}`. `USUAL` is unchanged in code: Admin = all, so Admin gets it. `users/schemas.py` `GrantIn`: `manage_secrets: bool = False` after `manage_playbooks`. Every "eight" in these docstrings becomes "nine".

### C. `SecretScope` and `require_secret_manager` (in `app/access/deps.py`)

```python
@dataclass(frozen=True)
class SecretScope:
    """The group a secrets request acts in (None: a platform secret), and whether it names an existing secret."""
    group_id: UUID | None
    existing: bool


def require_secret_manager(*, scope: Callable[..., Awaitable[SecretScope]]):
    """A dependency: a group secret needs the group seen (else 404) and Manage secrets in it (else 403); a platform
    secret needs an Owner: anyone else gets 404 for an existing one, which they do not see, and 403 to create one."""
    required = Permission.MANAGE_SECRETS.value

    async def secret_guard(
        request: Request, user: CurrentUser, access: CurrentAccess, target: Annotated[SecretScope, Depends(scope)]
    ) -> Access:
        if target.group_id is None:
            if not access.is_owner:
                status, detail = (404, NOT_FOUND) if target.existing else (403, FORBIDDEN)
                await deny(request, user, required=required, status=status, detail=detail)
            return access
        if not access.sees(target.group_id):
            await deny(request, user, required=required, status=404, detail=NOT_FOUND, group_id=target.group_id)
        if not access.allows(Permission.MANAGE_SECRETS, target.group_id):
            await deny(request, user, required=required, status=403, detail=FORBIDDEN, group_id=target.group_id)
        return access

    secret_guard.access_requirement = required
    return secret_guard
```

Also update the module docstring to name `require_secret_manager`.

### D. `app/vault/deps.py`

```python
async def secret_in(body: SecretIn) -> SecretIn:
    """The body of POST /api/secrets, read once for the guard and the handler."""
    return body

async def scope_of_secret(secret_id: UUID, db: DbSession) -> SecretScope:
    """The group of the path's secret. A secret that does not exist answers 404."""
    row = (await db.execute(select(Secret.server_group_id).where(Secret.id == secret_id))).first()
    if row is None:
        raise HTTPException(404, NOT_FOUND)
    return SecretScope(group_id=row.server_group_id, existing=True)

async def scope_of_new_secret(body: Annotated[SecretIn, Depends(secret_in)]) -> SecretScope:
    return SecretScope(group_id=body.group_id, existing=False)
```

### E. `app/vault/schemas.py`

```python
SecretName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]
EnvVar = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
SecretType = Literal["ssh_key", "password", "api_token", "database_credential"]  # = models.SECRET_TYPES

def _check_value(value: SecretStr) -> SecretStr:
    """8 bytes (without surrounding ASCII whitespace, as the redactor counts) to MAX_VALUE_SIZE bytes of UTF-8, no
    NUL. The messages never quote the value."""
    data = value.get_secret_value().encode()
    if b"\x00" in data:
        raise ValueError("a value cannot hold a NUL character")
    if len(data) > MAX_VALUE_SIZE:
        raise ValueError(f"a value is at most {MAX_VALUE_SIZE} bytes")
    if len(data.strip()) < MIN_VALUE_SIZE:
        raise ValueError(f"a value needs at least {MIN_VALUE_SIZE} bytes besides surrounding whitespace")
    return value

Value = Annotated[SecretStr, AfterValidator(_check_value)]

class SecretIn(BaseModel):
    name: SecretName
    group_id: UUID | None = None
    type: SecretType
    description: Description | None = None
    env_var: EnvVar | None = None
    rotate_by: date | None = None
    value: Value
    server_ids: list[UUID] = []

class SecretPatch(BaseModel):          # only the fields sent count (model_fields_set); null clears
    description: Description | None = None
    env_var: EnvVar | None = None
    rotate_by: date | None = None

class ValueIn(BaseModel):
    value: Value
    rotate_by: date | None            # required: a date or null

class ServersIn(BaseModel):
    server_ids: list[UUID]

class SecretOut(BaseModel):
    id: UUID; name: str; group_id: UUID | None; group_name: str | None; type: SecretType
    description: str | None; env_var: str | None; rotate_by: date | None; value_set_at: datetime
    created_at: datetime; updated_at: datetime; server_ids: list[UUID]; last_used_at: datetime | None

class UseOut(BaseModel):
    id: UUID; used_at: datetime; server_id: UUID | None; server_name: str | None; tool: str | None

class UsagePageOut(BaseModel):
    items: list[UseOut]; has_more: bool
```

An empty `description` after stripping is stored as `None` by the service.

### F. `app/vault/env_names.py`

```python
"""Environment variable names the shell or the loader acts on. The executor exports a secret under its env_var
before the command runs, so such a name would change how the approved command runs. The list stops the obvious ones;
it can never be complete."""

RESERVED = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "OLDPWD", "IFS", "ENV", "CDPATH", "TMPDIR", "TERM", "TZ",
    "LANG", "LANGUAGE", "HOSTNAME", "MAIL", "EDITOR", "VISUAL", "PAGER", "PS1", "PS2", "PS4", "PROMPT_COMMAND",
    "SHELLOPTS", "GLOBIGNORE", "UID", "EUID", "PPID", "GROUPS", "RANDOM", "SECONDS", "LINENO", "FUNCNAME", "_",
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PERL5LIB", "PERL5OPT", "RUBYLIB", "RUBYOPT", "NODE_OPTIONS",
    "NODE_PATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS",
})
RESERVED_PREFIXES = ("LD_", "DYLD_", "LC_", "BASH", "HIST", "SSH_", "SUDO_", "GIT_")


def is_reserved(name: str) -> bool:
    upper = name.upper()
    return upper in RESERVED or upper.startswith(RESERVED_PREFIXES)
```

### G. Service rules (`app/vault/secrets.py`)

Constants:

```python
REFUSALS = {
    "secrets_name_key": (409, "secret_name_taken"),
    "secrets_server_group_id_fkey": (422, "unknown_group"),
    "secret_grants_server_group_check": (422, "server_not_in_group"),
    "secret_grants_server_id_fkey": (422, "unknown_server"),
}
PAGE = 50
```

Helpers:

- `_fields(secret, group_name)` returns `{"name", "group", "type", "description", "env_var", "rotate_by"(iso)}`.
- `_server_names(db, secret_id)` returns `(ids, sorted names)`, from server rows only (`tool IS NULL`).
- `_check_servers(db, access, group_id, ids)`:
  - loads `Server` rows for the ids;
  - a missing id, or a server whose group `access.sees()` is false, gives 422 `unknown_server`;
  - for a group secret, a server of another group gives 422 `server_not_in_group`;
  - it dedupes and keeps order.
- `_out(...)` builds `SecretOut`.

`list_secrets(db, access)`:

- An Owner gets every secret.
- Anyone else gets `server_group_id IN` the groups where `access.allows(MANAGE_SECRETS, g)` (an Auditor: `[]`, without a query).
- Sorted by `lower(name), id`.
- Group names come from an outer join on `server_groups`.
- `server_ids` comes from one query on `secret_grants` (server rows).
- `last_used_at` comes from one `max(used_at) GROUP BY secret_id` query.

`create_secret(db, request, user, access, body)` runs in this order:

1. `env_var` reserved: 422 `env_var_reserved`.
2. The group does not exist: 422 `unknown_group`.
3. `lower(name)` exists: 409 `secret_name_taken`.
4. `_check_servers`.
5. Add `Secret`, then `flush_refusing(db, REFUSALS)`.
6. `DatabaseSecretBackend(db).put(secret.id, SecretValue(body.value.get_secret_value().encode()))`. On `keys.NoMasterKey`, raise `HTTPException(503, "vault_not_ready") from None`.
7. Add the `SecretGrant` rows, then `flush_refusing`.
8. Record `secret.created` with `change=changes({}, _fields(...) | {"servers": names})`.

Return 201 with `SecretOut`.

`update_secret`:

- Lock the row (`with_for_update`). Gone: 404 `not_found`.
- Apply the sent fields. A reserved `env_var`: 422.
- `changes(before, after)` is None: 409 `no_change`.
- Set `updated_at = func.now()`, flush, record `secret.changed`.

`rotate_secret`:

- Lock the row and `put` (NoMasterKey gives 503).
- Set `value_set_at = updated_at = func.now()` and `rotate_by`.
- `change = {"value": {"before": "[redacted]", "after": "[redacted]"}}`, plus `rotate_by` when it differs. Use `REDACTED` from `app.audit.events`.
- Record `secret.rotated`.

`set_servers`:

- Lock the row and run `_check_servers`.
- The same set: 409 `no_change`.
- Delete the removed server rows (never tool rows) and add the new ones, then `flush_refusing`.
- Record `secret.grants_changed` with `change={"servers": {"before": names, "after": names}}` and `detail={"added": [ids], "removed": [ids]}` (sorted str).

`usage_page(db, secret_id, page)`:

- `ORDER BY used_at DESC, id DESC LIMIT PAGE+1 OFFSET (page-1)*PAGE`.
- `has_more = len(rows) > PAGE`.

`delete_secret`:

- Lock the row, collect the fields and server names, and count the uses and the `max(used_at)`.
- Delete, flush, and record `secret.deleted` with `change=changes(fields|{"servers": names}, {})` and `detail={"uses": n, "last_used_at": iso|None}`.

### H. `release_server` (`app/vault/server_grants.py`)

```python
async def release_server(
    db: AsyncSession, request: Request, user: User, server: Server, *, group_secrets_only: bool
) -> list[Event]:
    """Removes the server's secret_grants rows, of its group's secrets only on a move or of every secret on a
    deletion, and gives one secret.grants_changed per secret for the caller to record before its own events.
    Call it before the move or the deletion is flushed. The trigger of migration 0020 stays as the backstop."""
```

1. Select the `(SecretGrant, Secret)` rows with `SecretGrant.server_id == server.id`. With `group_secrets_only`, add `Secret.server_group_id.is_not(None)`. Lock with `with_for_update(of=SecretGrant)` and order by `lower(Secret.name)`.
2. For each secret, the before names are its current server names. The after names are the same list without this server's name.
3. Delete the rows.
4. The event:
   - target: the secret;
   - context: the secret's group;
   - change: `{"servers": {"before": ..., "after": ...}}`;
   - detail: `{"added": [], "removed": [str(server.id)], "reason": "server_moved" if group_secrets_only else "server_deleted"}`.

### I. `rotationState` (`src/lib/secrets.ts`)

```ts
export type RotationState = { kind: "none" } | { kind: "due" } | { kind: "soon"; days: number };
/** "due" on or after the rotation date, "soon" in the 14 days before it. Both are ISO days (YYYY-MM-DD). */
export function rotationState(rotateBy: string | null, today: string): RotationState {
  if (rotateBy === null) return { kind: "none" };
  const days = Math.round((Date.parse(`${rotateBy}T00:00:00Z`) - Date.parse(`${today}T00:00:00Z`)) / 86_400_000);
  if (days <= 0) return { kind: "due" };
  if (days <= 14) return { kind: "soon", days };
  return { kind: "none" };
}
/** The person's local day as YYYY-MM-DD. */
export function todayOf(now: Date = new Date()): string { ... }
```

### J. Frontend page and dialog contract

Who may manage what: `secretScopes(platformRole, grants)` returns `{ platform: boolean; groupIds: string[] }`.

- An Owner gets `platform: true`, and `groupIds` holds every group id from `/server-groups`. The page passes them in: `secretScopes(me.user.platform_role, me.grants, groups)`.
- Anyone else gets `platform: false` and the `group_id`s of the grants with `manage_secrets`.
- The page is usable when `platform || groupIds.length > 0`.

**No-access card:**

- Title "Secrets".
- Text: "Secrets are managed by the Owner, and by Admins who hold Manage secrets in a server group. Ask the Owner if you need access."

**List card:**

- Title "Secrets" and a "New secret" button.
- A group filter: a `Select` with "All groups", "Platform" (Owners only) and each managed group by name.
- The table columns:
  - Name (description below it, muted);
  - Group (`group_name` or "Platform");
  - Type (`TYPE_LABELS`);
  - Environment variable (`env_var` or "—");
  - Servers (count);
  - Rotation:
    - `formatDay(rotate_by)` or "—";
    - badge "Rotation due" (destructive) for `due`;
    - "Due in N days" for `soon`, with "Due in 1 day" for one day;
  - Last used (`formatTime(last_used_at)` or "Never");
  - A row menu labelled `Actions for <name>`.
- The menu items are "Edit", "Rotate value", "Allowed servers", "Usage log" and "Delete".
- With no secrets, the card shows "No secrets yet." With nothing after the filter, it shows "No secrets in this group."

**Data:**

- The page reads `/auth/me`, `/secrets`, `/server-groups` and `/servers` with `Promise.all`.
- It refreshes `/secrets` with `useRefresh(refresh, noDialogOpen)` (`background: true`).
- A dialog's `onGone` (404) closes the dialog and reloads the list, with the `not_found` sentence shown in the page's alert.

**Value field:**

- `ssh_key`: a native `<textarea>` with `autoComplete="off" spellCheck={false}`, rows 6, styled with the `Input` classes.
- Any other type: `<Input type="password" autoComplete="new-password">`.
- The label is "Value". The field has no show button and no confirm field.
- `valueProblem(value)` is checked before sending; its sentence shows under the field and nothing is sent:
  - empty: "Enter the value.";
  - under 8 bytes: "A value needs at least 8 characters.";
  - over 64 KiB: "A value is at most 64 KiB.";
  - a NUL: "A value cannot hold a NUL character.".
- A 422 whose `body.detail` names the field `value` (`valueRefused(e)`) shows the same rule: "The value must be 8 bytes to 64 KiB, without a NUL character."

**New error sentences** in `messages.ts`:

| Code | Sentence |
|---|---|
| `secret_name_taken` | "A secret with this name exists already." |
| `env_var_reserved` | "The shell uses this environment variable name. Choose another." |
| `server_not_in_group` | "A group secret can be allowed only on servers of its group." |
| `vault_not_ready` | "The vault is not ready: the executor has not started yet. Nothing was saved." |
| `group_has_secrets` | "This group still holds secrets. Delete them first." |

## Steps

### 1. The ninth switch: Manage secrets, for Admins only, and a secret's name and type fixed in the database

**Files:**

- Create `backend/migrations/versions/0022_manage_secrets.py` (Code A).
- Modify `backend/app/access/permissions.py`, `backend/app/access/models.py` and `backend/app/users/schemas.py` (Code B; "eight" becomes "nine" in their docstrings).
- Modify these tests: `backend/tests/test_migrations.py`, `backend/tests/security/test_db_privileges.py`, `backend/tests/access/test_permissions.py`, `backend/tests/auth/test_me_access.py`, `backend/tests/users/test_set_access.py` and `backend/tests/users/test_users_invite.py`.

**Tests first:**

- `test_migrations.py`: `test_0022_goes_down_and_up_again_and_turns_it_on_for_admins`, in the style of the `0019` test:
  - downgrade to `0021`;
  - insert an admin and an operator grant (probe emails `*-0022@example.com`, group `Migration probe group 0022`);
  - upgrade to `0022` and assert admin `True`, operator `False`;
  - assert `has_column_privilege('megooitadmin_api','secrets','name','UPDATE')` and the same for `type` are `False`;
  - downgrade to `0021`: the column is gone and the privileges are `True`;
  - clean up in `finally`, then `upgrade_to_head()`.
- `test_migrations.py`: `test_an_operator_cannot_hold_manage_secrets` (IntegrityError, `role_grants_manage_secrets_check`).
- `test_db_privileges.py`: `API_COLUMN_GRANTS` for `secrets` UPDATE loses `name` and `type`.
- `test_permissions.py`:
  - `test_an_operator_may_never_hold_manage_secrets`;
  - the Operator `ALLOWED` assertion excludes both switches;
  - rename `..._none_of_the_eight` to `..._none_of_the_nine`.
- `test_set_access.py` and `test_users_invite.py`: an operator with `manage_secrets=True` gets 422; the grant event of an invite holds `manage_secrets`.
- `test_me_access.py`: the expected grants hold `"manage_secrets"`.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/test_migrations.py tests/security/test_db_privileges.py tests/access/test_permissions.py tests/auth/test_me_access.py tests/users
```

It fails on the missing revision, column and enum member. Implement, then run it again: it passes, `test_the_models_match_the_migrations` included. Then run the down-and-up check:

```
megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'
```

**Commit:** `feat(access): Manage secrets is the ninth switch, for Admins only`

### 2. The 422 route class that never repeats the input moves to a shared module

**Files:**

- Create `backend/app/core/routes.py` with `class NoInputRoute(APIRoute)`. Its docstring and code are the ones of `_NoInputRoute` in `backend/app/desktop/router.py` today, made public.
- Modify `backend/app/desktop/router.py`: delete the class, `from app.core.routes import NoInputRoute`, and `router = APIRouter(route_class=NoInputRoute)`. Drop the imports that become unused (`Callable`, `Coroutine`, `Any`, `RequestValidationError`, `APIRoute`) if nothing else uses them.

**Test first:** create `backend/tests/test_routes.py`.

- `test_a_422_keeps_the_errors_and_drops_the_input` builds a tiny FastAPI app with `APIRouter(route_class=NoInputRoute)` and a POST route taking `class Body(BaseModel): word: Annotated[str, StringConstraints(max_length=3)]`.
- It posts `{"word": "canary-value"}` and asserts:
  - the status is 422;
  - `"canary-value" not in response.text`;
  - `detail[0]["loc"] == ["body", "word"]`;
  - `detail[0]["type"] == "string_too_long"`.

It fails on the import.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/test_routes.py tests/desktop
```

It fails first, then passes. The desktop tests show the move changed nothing.

**Commit:** `refactor(core): the route class that keeps input out of a 422 is shared`

### 3. Secret request and response bodies, audit action names and reserved environment variable names

**Files:**

- Create `backend/app/vault/env_names.py` (Code F).
- Create `backend/app/vault/actions.py` with the 5 constants: `SECRET_CREATED = "secret.created"`, `SECRET_CHANGED = "secret.changed"`, `SECRET_ROTATED = "secret.rotated"`, `SECRET_GRANTS_CHANGED = "secret.grants_changed"` and `SECRET_DELETED = "secret.deleted"`.
- Create `backend/app/vault/schemas.py` (Code E). It imports `MIN_VALUE_SIZE` from `app.vault.redactor` and `MAX_VALUE_SIZE` from `app.vault.crypto`. A test asserts `SecretType` matches `models.SECRET_TYPES`.

**Tests first** (pure, no database):

- `backend/tests/vault/test_env_names.py`:
  - parametrized over every `RESERVED` name, in upper, lower and mixed case: `is_reserved` is True;
  - each prefix plus `X`: True;
  - `DB_PASSWORD`, `API_TOKEN`, `MY_PATH`, `GITHUB_TOKEN` (not `GIT_`) and `TERMINAL_ID`: False.
- `backend/tests/vault/test_secret_schemas.py`:
  - a 7-byte value fails;
  - `"  abcdefg  "` (7 bytes besides the whitespace) fails;
  - an 8-byte value passes;
  - a value with `\x00` fails;
  - 65,536 bytes pass and 65,537 fail;
  - a multi-byte UTF-8 value is counted in bytes (`"é"*4` = 8 bytes passes);
  - for each refusal, the canary is not in `str(exc)` or `exc.errors()`;
  - `repr(SecretIn(...))` does not hold the value;
  - name and env_var patterns;
  - a description over 500 characters fails;
  - `ValueIn` without `rotate_by` fails and with `null` passes;
  - `SecretOut.model_fields` holds no field containing `value` except `value_set_at`;
  - `typing.get_args(SecretType) == SECRET_TYPES`.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/vault/test_env_names.py tests/vault/test_secret_schemas.py
```

It fails on the imports. Implement, then run it again: it passes.

**Commit:** `feat(vault): the bodies of the secrets API, its actions and the reserved variable names`

### 4. The guard that lets an Owner, or a group's Manage secrets holder, manage a secret

**Files:**

- Modify `backend/app/access/deps.py` (Code C: `SecretScope`, `require_secret_manager`, and the docstring).
- Create `backend/app/vault/deps.py` (Code D).
- Create `backend/tests/secrets_helpers.py`. Its `async def person(api, clock, email, platform_role=None)` context manager is copied from `tests/access/test_access_deps.py`.

**Test first:** `backend/tests/vault/test_secret_guard.py`.

The fixture `probe_api(clean_vault, clock)` builds `create_app()` with probe routes:

- `GET /api/probe/secrets/{secret_id}` with `Depends(require_secret_manager(scope=scope_of_secret))`;
- `POST /api/probe/secrets` with `Depends(require_secret_manager(scope=scope_of_new_secret))`, taking `body: Annotated[SecretIn, Depends(secret_in)]`.

Secrets come from `vault_helpers.make_secret` and groups from `auth_helpers.make_group`. The tests:

- an Owner passes for a group secret and a platform secret, existing and new;
- an Admin of staging (usual switches) passes for a staging secret and gets:
  - 404 for a production secret;
  - 403 after `set_switch(grant.id, "manage_secrets", False)`;
  - 404 for an existing platform secret;
  - 403 for a new platform secret;
- an Operator of staging gets 403;
- an Auditor gets 403 for a group secret and 404 for an existing platform secret;
- a missing secret ID gives 404 `not_found` with no `access.denied`;
- each refusal leaves one `access.denied` with `result_detail.required == "manage_secrets"`, and its target is `None` for a platform refusal.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/vault/test_secret_guard.py tests/access tests/security/test_permission_coverage.py
```

It fails on the import, then passes.

**Commit:** `feat(access): require_secret_manager guards a group's secrets and keeps platform secrets for Owners`

### 5. List and create secrets through /api/secrets

**Files:**

- Create `backend/app/vault/secrets.py` with `list_secrets`, `create_secret` and the helpers of Code G.
- Create `backend/app/vault/router.py`:
  - `router = APIRouter(prefix="/secrets", tags=["secrets"], route_class=NoInputRoute)`;
  - `GET ""` takes `db: DbSession, access: CurrentAccess` and returns `list[SecretOut]`;
  - `POST ""` has `status_code=201` and `dependencies=[Depends(require_secret_manager(scope=scope_of_new_secret)), audited(actions.SECRET_CREATED)]`. It takes `body: Annotated[SecretIn, Depends(secret_in)]`, `request`, `db`, `user: CurrentUser` and `access: CurrentAccess`.
- Module docstring: "The routes under /api/secrets … No route returns a value, not even in a 422."
- Modify `backend/app/main.py`: `from app.vault.router import router as secrets_router`, and `api.include_router(secrets_router)` after `alerts_router`.
- `tests/security/test_permission_coverage.py`:
  - pin `"GET /api/secrets": "the list filters itself to the secrets the person manages"`;
  - add `test_the_secret_routes_need_manage_secrets`, listing every `/api/secrets…` route except the GET list and asserting `access_requirement(context) == "manage_secrets"`.
- `tests/security/test_audit_coverage.py`: add `test_the_secret_routes_declare_their_events` (POST gives `{"secret.created"}`; later steps extend it).

**Tests first:** `backend/tests/vault/test_secret_routes.py`.

The fixture uses `api, clock, clean_vault`. Each test registers a key with `vault_helpers.register_test_key()` unless it tests 503.

Create:

- An Owner creates a platform secret and a group secret, with servers from `auth_helpers.make_server`. The answer is 201 with exactly the `SecretOut` keys.
- A `secret_values` row exists (selected by `secret_id` as the owner).
- One `secret.created` event with the target, the context and the change of Code G (servers by name), and no value.
- An Admin with the switch creates in their group.
- An Admin creating a platform secret gets 403.
- `secret_name_taken` (in another case and another group): 409.
- `env_var_reserved` (`ld_preload`): 422.
- An unknown group, for the Owner: 422 `unknown_group`.
- An unknown server or a server of an unseen group: 422 `unknown_server`.
- A server of another group: 422 `server_not_in_group`.
- No key: 503 `vault_not_ready`, and no `secrets` row, no `secret_grants` row and no event remain.

List:

- An Owner sees all.
- An Admin sees only the groups where they hold the switch, never a platform one.
- An Operator and an Auditor get `[]`.
- `last_used_at` comes from a `secret_usage` row inserted as the owner.
- `server_ids` excludes tool rows.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/vault/test_secret_routes.py tests/security/test_permission_coverage.py tests/security/test_audit_coverage.py tests/security/test_auth_coverage.py
```

It fails on 404 routes, then passes.

**Commit:** `feat(vault): an Owner or a secrets manager lists and creates secrets, values write-only`

### 6. Change a secret's details and rotate its value

**Files:**

- Add `update_secret` and `rotate_secret` to `backend/app/vault/secrets.py` (Code G).
- Add the routes to `backend/app/vault/router.py`. Both use the guard `require_secret_manager(scope=scope_of_secret)`:
  - `PATCH /{secret_id}` (body `SecretPatch`, `audited(SECRET_CHANGED)`);
  - `PUT /{secret_id}/value` (body `ValueIn`, `audited(SECRET_ROTATED)`).
- Both return `SecretOut`.
- Extend `test_the_secret_routes_declare_their_events` with both.

**Tests first:** add these to `backend/tests/vault/test_secret_routes.py`.

PATCH:

- Changes the description, env_var and rotate_by. The `secret.changed` event holds only the differing fields.
- `env_var: null` clears it.
- A reserved name: 422.
- The same values: 409 `no_change`.
- `name` or `type` in the body is ignored. Pydantic's default `extra="ignore"` means a name sent does not change it; assert the name is unchanged.
- A deleted secret: 404.

Rotate:

- 200. `value_set_at` moves.
- The sealed `ciphertext` (read as the owner) differs from before.
- The event change is `{"value": {"before": "[redacted]", "after": "[redacted]"}}`, plus `rotate_by` when it changed.
- The same value again is still one more `secret.rotated`.
- No key: 503, and `ciphertext` and `value_set_at` are unchanged.
- A short value: 422 without the input.
- An Admin of another group: 404. An Admin without the switch: 403.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/vault/test_secret_routes.py tests/security/test_permission_coverage.py tests/security/test_audit_coverage.py
```

It fails, then passes.

**Commit:** `feat(vault): a secret's details change and its value rotates, each audited without the value`

### 7. Set the servers a secret is allowed on, and read its usage log

**Files:**

- Add `set_servers` and `usage_page` (Code G).
- Add the routes:
  - `PUT /{secret_id}/servers` (body `ServersIn`, `audited(SECRET_GRANTS_CHANGED)`), which returns `SecretOut`;
  - `GET /{secret_id}/usage?page=N` (`page: int = Query(1, ge=1)`), which returns `UsagePageOut`.
- Both use the guard with `scope_of_secret`.
- Extend `test_the_secret_routes_declare_their_events`.

**Tests first:** `backend/tests/vault/test_secret_servers_usage.py`.

Servers:

- PUT replaces the set. One event holds the before and after names and `added` and `removed` IDs.
- A tool row inserted as the owner survives the PUT.
- The same set: 409 `no_change`.
- A server of another group for a group secret: 422 `server_not_in_group`.
- A platform secret takes servers of any group (Owner).
- An unknown server: 422 `unknown_server`.

Usage:

- Insert 51 `secret_usage` rows as the owner with increasing `used_at`.
- Page 1 holds 50 rows, newest first, with `has_more` True. Page 2 holds 1 row with `has_more` False.
- A row whose server was deleted has `server_id` None and keeps `server_name`.
- `page=0`: 422.
- An Auditor: 403. An Admin without the switch: 403.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/vault/test_secret_servers_usage.py tests/security/test_permission_coverage.py tests/security/test_audit_coverage.py
```

It fails, then passes.

**Commit:** `feat(vault): the allowed servers are set as one whole and the usage log reads in pages`

### 8. Delete a secret, and refuse to delete a group that still holds secrets

**Files:**

- Add `delete_secret` (Code G).
- Add `DELETE /{secret_id}` with `status_code=204`, the guard and `audited(SECRET_DELETED)`. It returns `Response(status_code=204)`.
- Modify `backend/app/inventory/service.py` `delete_group`:
  - after the `group_has_servers` check, `if await db.scalar(select(func.count()).select_from(Secret).where(Secret.server_group_id == group.id)): raise HTTPException(409, "group_has_secrets")`;
  - add `"secrets_server_group_id_fkey": (409, "group_has_secrets")` to its `flush_refusing` map.
- Extend `test_the_secret_routes_declare_their_events`.

**Tests first:**

- `backend/tests/vault/test_secret_delete.py`:
  - 204. The `secrets`, `secret_values`, `secret_grants` and `secret_usage` rows are gone (read as the owner).
  - `secret.deleted` holds every field and the servers in `change` (before only) and `detail == {"uses": 2, "last_used_at": <iso>}`.
  - A second DELETE: 404.
  - An Admin of another group: 404.
  - A non-Owner on a platform secret: 404.
- `backend/tests/inventory/test_group_delete.py`: `test_a_group_that_holds_a_secret_answers_409_and_stays`. Its secret comes from `vault_helpers.make_secret("probe", staging.id)`: 409 `group_has_secrets`, the group exists and there is no `server_group.deleted` event.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/vault/test_secret_delete.py tests/inventory/test_group_delete.py tests/security/test_audit_coverage.py tests/security/test_permission_coverage.py
```

It fails, then passes.

**Commit:** `feat(vault): a secret is deleted with its usage log, and a group with secrets stays`

### 9. A moved or deleted server loses its secret access with an event per secret

**Files:**

- Create `backend/app/vault/server_grants.py` (Code H).
- Modify `backend/app/inventory/servers.py`.

In `update_server`, when `target is not group`:

1. Before `server.server_group_id = target.id`, call `secret_events = await release_server(db, request, user, server, group_secrets_only=True)`.
2. When recording, record the secret events before `server.moved`.
3. `secret_events = []` when the server does not move.

In `delete_server`:

1. After `delete_rules_of`, add `events += await release_server(db, request, user, server, group_secrets_only=False)`.
2. Keep `[*events, event]`.

**Tests first:** `backend/tests/inventory/test_server_secret_grants.py`.

Set-up: an Owner signs in. Secrets come from `vault_helpers.make_secret`. Grants are inserted as the owner:

- `alpha` and `beta`: group secrets of staging, allowed on `web-1`;
- `shared`: a platform secret, allowed on `web-1` and `web-2`.

The tests:

- PATCH `web-1` to production (`{"group_id": production}`):
  - two `secret.grants_changed` events (alpha, beta), each with `reason == "server_moved"` and `removed == [web-1 id]`, recorded before `server.moved`;
  - `shared` still allowed on `web-1`;
  - no grant left for alpha or beta.
- DELETE `web-1`: three events with `reason == "server_deleted"`, and `shared`'s after-list is `["web-2"]`.
- A PATCH that does not move records none.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/inventory/test_server_secret_grants.py tests/inventory/test_server_edit.py tests/inventory/test_server_remove.py
```

It fails, then passes.

**Commit:** `feat(inventory): a moved or deleted server's lost secret access is audited`

### 10. The secret-API security suite holds the "done when"

**Files:**

- Create `backend/tests/security/test_secret_api.py`.
- Modify `backend/tests/security/test_access_events.py` and `AGENTS.md`: add "secret-api" to the suites `make test-security` runs, with one sentence: "The secret-API suite sends a canary value through every secrets route and refusal and finds it in no answer, event, log or table; no response model has a value field; and a secret created through the API is injected by the executor and its use shows in the usage log."

**Tests in `test_secret_api.py`:**

The canary is `b"mita43-canary-" + os.urandom(8).hex().encode()`. Reuse `forms()` and `assert_no_form()`: import them from `test_secret_leak` (`from test_secret_leak import assert_no_form`, as `test_audit_coverage` imports from `test_socket_coverage`).

1. `test_a_canary_goes_nowhere_through_every_route_and_refusal(api, clock, clean_vault, caplog)`:
   - set `caplog.set_level(logging.DEBUG)`;
   - send the canary through:
     - create with no key (503), then `register_test_key()`;
     - create OK;
     - create with a taken name;
     - rotate OK;
     - rotate too short (`canary[:5]`);
     - rotate too long (`canary * 5000`);
     - rotate with a NUL;
     - a wrong body (`{"value": canary, "rotate_by": "x"}`);
     - an env_var refusal;
     - PATCH, PUT servers, GET usage and the list;
   - for each response, assert no form is in the body or any header value;
   - then, as the owner, no form is in any `audit_log` row (`SELECT * ... ::text`);
   - no form is in any column of any table: walk `information_schema.columns` as `test_vault_storage.test_a_canary_value_appears_nowhere_in_the_database` does, and reuse its query helper if one exists;
   - no form is in any `caplog` record message or args.
2. `test_no_secrets_response_model_has_a_value_field`:
   - read `create_app().openapi()`;
   - for every path under `/api/secrets`, for each operation's responses, resolve the `$ref` schemas recursively;
   - assert no property is named `value`, and none ends in `value` except `value_set_at`.
3. `test_a_secret_created_through_the_api_is_injected_and_its_use_logged(api, clock, executor_door, fake_server)`:
   - `executor_helpers.server(fake_server, "api-01")`;
   - an Owner creates `TEST_SECRET` (env_var `TEST_SECRET`, group the server's group, `server_ids=[server.id]`) with the canary;
   - POST `/internal/executions` with `bearer()`, command `printf %s "$TEST_SECRET"`;
   - the output holds `[REDACTED:TEST_SECRET]` and no form of the canary;
   - `GET /api/secrets/{id}/usage` has one item with the server's name.
   - The `executor` fixture registers the key, so do not call `register_test_key` here.
4. `test_the_api_role_cannot_change_a_secrets_name_type_or_group`: parametrized over the three `UPDATE` statements, run through `SessionLocal`; each raises `ProgrammingError` with `permission denied`.

**`test_access_events.py`:** add `test_a_refusal_on_a_platform_secret_is_recorded`. An Admin PATCHes an Owner's platform secret: 404, and one `access.denied` with `target_type` None, `required == "manage_secrets"` and `route == "PATCH /api/secrets/{secret_id}"`.

**Run:**

```
megoocolab-runner services run test -- uv run pytest tests/security/test_secret_api.py tests/security/test_access_events.py
```

These tests check behaviour that already exists, so they should pass. If one fails, fix the leak in the code from steps 5 to 9.

**Commit:** `test(security): the secret-API suite proves no value leaves through the API`

### 11. Frontend: the ninth switch in the access form and the profile, and the new error sentences

**Files:**

- Modify `frontend/src/lib/access.ts`:
  - append `"manage_secrets"` to `PERMISSIONS`;
  - add the label `manage_secrets: "Manage secrets"`;
  - `canHold` refuses `manage_playbooks` and `manage_secrets` to an operator, and its doc comment says so.
- Modify `frontend/src/components/settings/access-form.tsx`: after the existing note paragraph, add a second `<p className="text-sm text-muted-foreground">` with "Manage secrets lets an Admin create, rotate and delete the group's secrets and read their usage log. An Operator cannot hold it."
- Modify `frontend/src/lib/auth/messages.ts`: add the 5 sentences of Code J.
- Update fixtures and tests:
  - `src/lib/__tests__/access.test.ts`
  - `src/components/settings/__tests__/access-form.test.tsx`
  - `src/components/settings/__tests__/invite-dialog.test.tsx`
  - `src/components/profile/__tests__/profile-page.test.tsx`
  - `src/lib/auth/__tests__/messages.test.ts`

**Tests first:**

- `access.test.ts`: `canHold("operator","manage_secrets")` is false; `switchesFor("admin").manage_secrets` is true; `switchesFor("operator").manage_secrets` is false.
- `access-form.test.tsx`:
  - the "Manage secrets in staging" checkbox is disabled for an Operator and enabled for an Admin;
  - the new note text is shown.
- `profile-page.test.tsx`: an Admin grant with `manage_secrets: true` lists "Manage secrets".
- `messages.test.ts`: the 5 new pairs.
- Add `manage_secrets` to every grant fixture so the types compile.

**Run:**

```
npx vitest run src/lib/__tests__/access.test.ts src/components/settings/__tests__/access-form.test.tsx src/components/settings/__tests__/invite-dialog.test.tsx src/components/profile/__tests__/profile-page.test.tsx src/lib/auth/__tests__/messages.test.ts
```

Then `npx tsc --noEmit` and `npx eslint` on the changed files. They fail first, then pass.

**Commit:** `feat(settings): Manage secrets is the ninth switch an Admin can hold`

### 12. Frontend: secret types, API calls, rotation state and value checks

**Files:** create `frontend/src/lib/secrets.ts`. It exports:

- `SECRET_TYPES`, `SecretType` and `TYPE_LABELS` ("SSH key", "Password", "API token", "Database credential").
- Types:
  - `Secret`, which mirrors `SecretOut`;
  - `SecretUse` and `UsagePage`;
  - `NewSecret` (`{name, group_id, type, description, env_var, rotate_by, value, server_ids}`);
  - `SecretPatch`.
- Calls through `apiFetch`:
  - `listSecrets(background = false)` (`GET /secrets`);
  - `createSecret(body)` (POST);
  - `updateSecret(id, patch)` (PATCH);
  - `rotateSecret(id, { value, rotate_by })` (PUT `/secrets/{id}/value`);
  - `setSecretServers(id, serverIds)` (PUT `/secrets/{id}/servers`, body `{server_ids}`);
  - `secretUsage(id, page = 1)` (`GET /secrets/{id}/usage`, with `?page=` only when > 1);
  - `deleteSecret(id)` (DELETE).
- `rotationState` and `todayOf` (Code I).
- `formatDay(iso)`: `Intl.DateTimeFormat("en-GB", { dateStyle: "medium", timeZone: "UTC" })` on `${iso}T00:00:00Z`.
- `valueProblem(value): string | null` (Code J; bytes through `TextEncoder`, trimmed of ASCII whitespace for the minimum).
- `valueRefused(e: unknown): boolean`.
- `secretScopes(platformRole, grants, groups)` (Code J).
- `VALUE_RULE`, the sentence of Code J.

**Tests first:** `frontend/src/lib/__tests__/secrets.test.ts`. Mock `@/lib/api` as the other lib tests do.

- `rotationState`:
  - null gives none;
  - today and yesterday give due;
  - 1 day gives soon/1;
  - 14 days gives soon/14;
  - 15 days gives none;
  - across a month end.
- `todayOf(new Date(2026, 0, 5, 23, 30))` gives `"2026-01-05"`.
- `valueProblem`:
  - `""`;
  - `"1234567"`;
  - `"  1234567  "`;
  - `"12345678"` gives null;
  - `"é".repeat(4)` gives null;
  - a NUL;
  - 65,537 bytes.
- `secretScopes`:
  - an Owner gets `platform` and every group;
  - an Admin gets only the grants with `manage_secrets`;
  - an Auditor gets nothing.
- `valueRefused` with a 422 whose `body.detail` holds `{loc:["body","value"]}`.
- Each call uses the right path, method and body.

**Run:**

```
npx vitest run src/lib/__tests__/secrets.test.ts
```

Then `npx tsc --noEmit` and `npx eslint src/lib/secrets.ts src/lib/__tests__/secrets.test.ts`.

**Commit:** `feat(secrets): the secrets API's types and calls for the page`

### 13. Frontend: the server checklist and the New secret and Edit dialog

**Files:**

- Create `frontend/src/components/secrets/server-checklist.tsx`. Props: `{ servers: Server[]; groupId: string | null; selected: string[]; onChange: (ids: string[]) => void }`.
  - A filter `Input` (aria-label "Filter servers") matches the name or address, case-insensitively.
  - When `groupId` is set, only that group's servers show.
  - When `groupId` is null (platform), servers are grouped under a heading per `group_name`, sorted.
  - Each server is a `Checkbox` with the aria-label of the server's name, and its address muted.
  - With none: "No servers in this group yet."
- Create `frontend/src/components/secrets/secret-dialog.tsx`. Props: `{ secret: Secret | null (null = new); open; onOpenChange; groups: {id: string; name: string}[] (managed); platform: boolean; servers: Server[]; onSaved: () => void; onGone: () => void }`.
  - The form is rendered inside `DialogContent` with `key={secret?.id ?? "new"}`, so it remounts on every open.

New secret:

- Name (hint "Letters, digits, dot, dash and underscore, up to 64.").
- Group: a `Select` of `groups`, plus "Platform (no group)" when `platform`. It defaults to the first group, or platform when there is none. Changing it clears the servers.
- Type: a `Select` of `TYPE_LABELS`, default `password`.
- Value (Code J).
- Environment variable (optional).
- Description (optional).
- Rotate by (`<Input type="date">`, optional).
- "Allowed on" with the `ServerChecklist`.
- The "Create secret" button sends `createSecret`.

Edit:

- Name, group and type are shown as read-only text.
- Environment variable, description and rotate by are editable.
- "Save" sends only the differing fields. With none, it shows `messageFor("no_change")` without a request.

Errors:

- `ApiError` 404: `onGone()`.
- `valueRefused`: `VALUE_RULE` under the value field.
- Anything else: `messageFor(detail)` in an `Alert`.

**Tests first:** `frontend/src/components/secrets/__tests__/server-checklist.test.tsx` and `secret-dialog.test.tsx`.

- The checklist filters, groups for a platform secret and reports the ticked ids.
- The dialog:
  - sends the exact create body, with an empty optional field sent as null;
  - an `ssh_key` type renders a textbox that is a textarea (`tagName === "TEXTAREA"`), and `password` renders `input[type=password][autocomplete=new-password]`;
  - a short value shows the sentence and sends nothing;
  - `secret_name_taken`, `env_var_reserved` and `vault_not_ready` show their sentences;
  - 404 calls `onGone`;
  - Edit shows name, group and type read-only and sends only the changed field;
  - "Platform (no group)" is offered only when `platform`;
  - reopening after a cancel shows an empty value field.

**Run:**

```
npx vitest run src/components/secrets/__tests__/server-checklist.test.tsx src/components/secrets/__tests__/secret-dialog.test.tsx
```

Then `npx tsc --noEmit` and `npx eslint src/components/secrets`.

**Commit:** `feat(secrets): the dialog that creates a secret and edits its details`

### 14. Frontend: the Rotate value and Delete dialogs

**Files:**

- Create `frontend/src/components/secrets/rotate-dialog.tsx`. Props: `{ secret: Secret | null; open; onOpenChange; onRotated; onGone }`.
  - Title "Rotate the value of <name>".
  - The description reads "The old value is gone at once. Commands that use it get the new one."
  - The value field follows Code J, by `secret.type`.
  - "Next rotation" is an `<Input type="date">`, prefilled with `secret.rotate_by ?? ""`, with empty sending null.
  - The "Rotate value" button calls `rotateSecret(id, { value, rotate_by })`.
  - The form is keyed by `secret.id` and remounts on open.
- Create `frontend/src/components/secrets/delete-secret-dialog.tsx`, in the pattern of `delete-group-dialog.tsx`. Props: `{ secret: Secret | null; open; onOpenChange; onDeleted; onGone }`.
  - Title "Delete <name>?".
  - The description reads "Its value, its allowed servers and its usage log are deleted. The audit log keeps its events."
  - Buttons "Cancel" and "Delete secret" (destructive).
  - It asks once, without typing the name.
  - 404 calls `onGone`. Other errors use `messageFor`.

**Tests first:** `frontend/src/components/secrets/__tests__/rotate-dialog.test.tsx` and `delete-secret-dialog.test.tsx`.

- Rotate:
  - sends `{value, rotate_by}`, and clearing the date sends `rotate_by: null`;
  - an ssh_key secret gets a textarea;
  - a short value sends nothing;
  - `vault_not_ready` shows its sentence;
  - a 422 for the value shows `VALUE_RULE`;
  - 404 calls `onGone`;
  - the value is empty when it reopens.
- Delete sends `DELETE /secrets/{id}` once and calls `onDeleted`. A failure shows the sentence.

**Run:**

```
npx vitest run src/components/secrets/__tests__/rotate-dialog.test.tsx src/components/secrets/__tests__/delete-secret-dialog.test.tsx
```

Then `npx tsc --noEmit` and `npx eslint src/components/secrets`.

**Commit:** `feat(secrets): rotating a value and deleting a secret, each in its own dialog`

### 15. Frontend: the Allowed servers and Usage log dialogs

**Files:**

- Create `frontend/src/components/secrets/allowed-servers-dialog.tsx`. Props: `{ secret: Secret | null; servers: Server[]; open; onOpenChange; onSaved; onGone }`.
  - Title "Servers <name> is allowed on".
  - It shows a `ServerChecklist` with `groupId = secret.group_id`, prefilled with `secret.server_ids`.
  - "Save" calls `setSecretServers`. The same set shows `messageFor("no_change")` without a request.
  - `unknown_server` and `server_not_in_group` show their sentences. 404 calls `onGone`.
- Create `frontend/src/components/secrets/usage-dialog.tsx`. Props: `{ secret: Secret | null; open; onOpenChange; onGone }`.
  - On open it loads `secretUsage(id, 1)`.
  - A table has the columns When (`formatTime`), Server (`server_name`, with " (removed)" when `server_id` is null) and Tool (`tool ?? "—"`).
  - With no rows: "Not used yet."
  - A note reads "The command and who approved it are in the audit log."
  - When `has_more`, a "More" button loads the next page. Pages are joined by `id`, so no row shows twice, as `joined()` in `components/audit/sessions-list.tsx` does.
  - 404 calls `onGone`.

**Tests first:** `frontend/src/components/secrets/__tests__/allowed-servers-dialog.test.tsx` and `usage-dialog.test.tsx`.

- Allowed servers:
  - prefilled ticks;
  - sends the new set;
  - an unchanged set shows "Nothing has changed." and sends nothing;
  - a platform secret shows the servers of every group.
- Usage:
  - rows render;
  - a removed server is marked;
  - "More" asks for page 2, appends, and drops a duplicate id;
  - the button is gone when `has_more` is false;
  - an empty log shows "Not used yet.".

**Run:**

```
npx vitest run src/components/secrets/__tests__/allowed-servers-dialog.test.tsx src/components/secrets/__tests__/usage-dialog.test.tsx
```

Then `npx tsc --noEmit` and `npx eslint src/components/secrets`.

**Commit:** `feat(secrets): the allowed servers and the usage log of a secret`

### 16. Frontend: the Secrets page with its list, filter, row menu and no-access card

**Files:**

- Create `frontend/src/components/secrets/secrets-page.tsx` (Code J).
  - It holds one state per dialog: `editing: Secret | null | undefined` (undefined is closed, null is new), plus `rotating`, `allowing`, `usage` and `deleting` (`Secret | null`).
  - The foreground read runs `Promise.all` of `/auth/me` (type `Me` from `@/components/profile/profile-page`), `listSecrets()`, `/server-groups` and `/servers`.
  - The background refresh is `useRefresh(refresh, all dialogs closed)` and replaces only the secrets.
  - Use the read-number guard of `servers-page.tsx`.
  - The group filter is a page state, filtered in the browser.
  - The page passes each dialog the managed groups (`secretScopes`) and `servers`.
  - `onSaved`, `onRotated`, `onDeleted` and `onGone` close the dialog and reload. `onGone` also sets the page alert to `messageFor("not_found")`.
- Modify `frontend/src/app/(app)/secrets/page.tsx`: keep `metadata` and render `<SecretsPage />`. If `servers/page.tsx` wraps its page in `<Suspense>`, wrap this one too.

**Tests first:** `frontend/src/components/secrets/__tests__/secrets-page.test.tsx`. Mock `apiFetch` by path; the fixtures are an Owner `Me`, an Admin `Me` and an Auditor `Me`.

- The Owner sees all rows. A platform row shows "Platform". The filter offers "Platform".
- The Admin sees no "Platform" filter option. The New secret dialog's group select holds only the groups where they hold the switch.
- The filter narrows the rows.
- Badges: "Rotation due" for a past date, "Due in 3 days", and nothing for 20 days ahead. Fix today with `vi.setSystemTime`.
- "Last used" shows "Never" for null.
- The row menu has its five items, and each opens its dialog (assert the dialog heading).
- The Auditor and a person without the switch see the no-access card text and no table, and `/secrets` answering `[]` does not show "No secrets yet."
- An empty list shows "No secrets yet."

**Run:**

```
npx vitest run src/components/secrets/__tests__/secrets-page.test.tsx
```

Then `npx tsc --noEmit` and `npx eslint src/components/secrets src/app/(app)/secrets/page.tsx`.

**Commit:** `feat(secrets): the Secrets page manages secrets end to end`

## Self-review

| Design requirement | Steps |
|---|---|
| Ninth switch, Admins on at the upgrade, Operators refused (schema and database) | 1, 11 |
| Name and type fixed by the database | 1, 10 |
| `NoInputRoute` shared | 2 |
| Reserved names | 3, 5, 6 |
| Value rules | 3, 12 |
| Guard: platform secrets for Owners only, 404 and 403 rules, `access.denied` | 4, 10 |
| The seven routes and their audit events | 5–8 |
| Errors table | 5–8 |
| 503 with nothing stored | 5, 6 |
| `group_has_secrets` | 8, 11 |
| Lost access on a move or deletion | 9 |
| Canary, OpenAPI and end-to-end tests; AGENTS.md | 10 |
| Permission and audit coverage | 5–8 |
| Database privileges and migration tests | 1 |
| Page, dialogs, rotation badges, Last used, usage "More", no-access card, list refresh, value field remounting and autocomplete | 12–16 |

Nothing touches tool rows, the executor or storage.

## Final verification

From `backend/`:

- `megoocolab-runner services run test -- uv run pytest`
- `megoocolab-runner services run image -- uv run pytest -m docker`
- `megoocolab-runner services run stack -- uv run pytest -m stack`

From the root: `make test-security`.

From `frontend/`:

- `npx tsc --noEmit`
- `npx eslint src`
- `npm test`
- `megoocolab-runner services run web -- npm run test:image`

The migration down-and-up check:

```
megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'
```

The backend has no parallel runner installed (no `pytest-xdist`), so the suites run in their documented serial form.
