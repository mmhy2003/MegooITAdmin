# MITA-60 plan: the agent's knowledge loop

## Goal

An agent starts a task with the server's profile and the closest earlier fixes, writes down what fixed a problem linked to the commands that ran, and solves the same fault in fewer steps the second time.

## Architecture

The MCP gateway gets two tools: `recall`, which only the worker may call before a LiteLLM turn, and `resolution_worked`; session tokens carry a purpose that decides which tools they open. The agent worker stores what was given as a `knowledge_given` row and runs write-ups in a loop of its own, with the profile's own driver. Two backend loops, `kb/summaries.py` and `kb/facts.py`, write interaction summaries and server facts from records, without a model.

## Conventions for every step

- Backend commands run from `backend/`, frontend commands from `frontend/`. Paths below are from the repository root.
- Backend tests: `megoocolab-runner services run test -- uv run pytest -q <files>`; add `-n auto` when a command covers more than a few files. The backend has no linter. Frontend: `npx vitest run <files>`, `npx tsc --noEmit`, `npx eslint <files>`.
- `record()` always comes last before the commit: it holds the audit chain lock. Audit values are JSON without floats.
- No log line and no audit event holds an entry's text, facts, a message or the evidence.
- Commit subjects follow `type(area): sentence`; the body says why; the last line is `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- No new service, port or required variable is needed, so `megoocolab.toml` does not change.
- Read `frontend/node_modules/next/dist/docs` before writing Next code (AGENTS.md).

## Names used across steps

| Name | Where | Made in step |
|---|---|---|
| `AgentWriteUp`, `WRITE_UP_STATES`, `SUMMARY_STATES`, `KNOWLEDGE_GIVEN = "knowledge_given"` | `app/agents/models.py` | 1 |
| `KbFacts`, `KbEntryCommand`, `KbWorked` | `app/kb/models.py` | 1 |
| `PlatformAuthor(session=None, touched_group_ids=())` | `app/kb/service.py` | 2 |
| `Scope.reader`, `Scope.reads_all` | `app/kb/search.py` | 3 |
| `tokens.make(key, session_id, purpose="agent")`, `tokens.read(key, token) -> (UUID, purpose) or None`, `Identity.purpose`, `tools_for(purpose)` | `app/gateway/` | 4 |
| `Hit.code`, `Hit.rare`, `Hit.distance`; `servers_in`, `recall_terms`, `strong`, `cut` | `app/kb/search.py`, `app/kb/recall.py` | 5 |
| tool `recall`, `service.facts_of` | `app/gateway/tools/recall.py`, `app/kb/service.py` | 6 |
| `knowledge.ask(...)`, `prompt.knowledge_block` | `app/agents/worker/knowledge.py`, `app/agents/prompt.py` | 7 |
| `links.link`, `links.wrote`, `links.received_at`, `links.changed_after` | `app/gateway/links.py` | 9, 10 |
| `write_up_request.with_request`, `Turn.max_model_calls` | `app/agents/` | 11 |
| `changed.last_change`, `changed.write_up_owed`, `turn_lock`, `WriteUps` | `app/agents/changed.py`, `app/agents/worker/` | 12, 13 |
| `WriteUpOut` | `app/agents/schemas.py` | 14 |
| `summary_text.Record`, `summary_text.layout`, `summaries.run_pass`, `SummaryLoop` | `app/kb/` | 15, 16 |
| `fact_lines.build`, `facts.run_pass`, `facts.leave`, `FactsLoop` | `app/kb/` | 18, 19, 20 |

## File map

**Backend, new:** `migrations/versions/0041_agent_kb_loop.py`; `app/agents/changed.py` (what counts as a change and as an owed write-up); `app/agents/write_up_request.py` (the platform's request); `app/agents/worker/knowledge.py` (asks `recall`); `app/agents/worker/lock.py` (a session's turn lock); `app/agents/worker/write_ups.py` (the loop); `app/gateway/links.py` (commands, received, worked); `app/gateway/tools/recall.py`; `app/kb/recall.py` (pure rules); `app/kb/loops.py` (one pass at a time); `app/kb/summary_text.py`, `app/kb/summaries.py`; `app/kb/fact_lines.py`, `app/kb/facts.py`; `app/collector/checks/system.sh`.

**Backend, changed:** `app/kb/{models,schemas,service,search,stale,router,deps,actions}.py`; `app/access/deps.py`; `app/gateway/{tokens,identity,main,dispatch,passage_loop}.py`, `app/gateway/tools/{__init__,kb}.py`; `app/relay/identity.py`; `app/agents/{models,driver,limits,litellm_driver,acp_driver,acp_names,prompt,replay,audit,actions,schemas,sessions_service,socket}.py`, `app/agents/worker/{runner,store,__main__}.py`; `app/audit/router.py`; `app/embedding/service.py`; `app/inventory/servers.py`; `app/checks/models.py`, `app/collector/checks/{__init__,parse}.py`; `app/core/config.py`, `app/main.py`.

**Frontend, changed:** `src/lib/kb/{api,format}.ts`, `src/lib/assistant/{api,socket,chat,timeline}.ts`, `src/lib/checks.ts`; `src/components/kb/{state-badge,entry-table,entry-page,entry-editor,review-queue,review-pane,kb-page}.tsx`; `src/components/assistant/conversation.tsx`; `src/app/(app)/knowledge-base/new/page.tsx`. **New:** `src/components/kb/{facts-card,commands-table,worked-list}.tsx`, `src/components/assistant/{given-line,write-up-block}.tsx`.

**Tests and docs:** the test files named in each step, `backend/tests/{incident,model_stub,test_stack}.py`, `AGENTS.md`, `README.md`.

## Choices this plan makes inside the design

- A platform entry has no group, so a followed platform resolution links no commands: everyone signed in reads it, and a command belongs to one group's readers.
- An automatic profile whose notes were never written is removed when its server is deleted or moved. There are no old notes to keep, and it would block the deletion of the group.
- An empty platform version can't be verified or restored (`nothing_written`), as there is no text to confirm.
- A write-up token works only while a `running` row exists, on open sessions too.
- "Rare" for the floor means: held by at most 5 or one tenth of the searched entries, and not a common word. "Close enough" is a cosine distance of at most 0.4.

---

## Code A: migration 0041

```python
"""The agent's knowledge loop: write-ups, the commands and sessions behind a resolution, server facts, summaries.

Revision ID: 0041
Revises: 0040
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None

API, AGENT = "megooitadmin_api", "megooitadmin_agent"
GATEWAY, RELAY = "megooitadmin_gateway", "megooitadmin_relay"
KINDS = ("containers", "processes", "services", "logins", "updates", "certificates")
WRITE_UP_STATES = ("running", "done", "nothing_written", "stopped", "failed", "skipped")
EXECUTION_COLUMNS = "id, tool_call_id, server_id, exit_status, error, started_at, finished_at"
NOW = sa.text("now()")


def _in(values):
    return ", ".join(f"'{value}'" for value in values)


def _check(table, name, condition):
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, condition)


def upgrade():
    when = sa.DateTime(timezone=True)
    op.create_table(
        "agent_write_ups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("attempt", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("started_at", when, server_default=NOW, nullable=False),
        sa.Column("finished_at", when),
        sa.Column("entry_id", sa.Uuid()),
        sa.Column("entry_version", sa.Integer()),
        sa.Column("input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cost_microusd", sa.BigInteger()),
        sa.CheckConstraint(f"state IN ({_in(WRITE_UP_STATES)})", name="agent_write_ups_state_check"),
        sa.CheckConstraint("(state = 'running') = (finished_at IS NULL)", name="agent_write_ups_finished_check"),
        sa.CheckConstraint("attempt BETWEEN 1 AND 2", name="agent_write_ups_attempt_check"),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND coalesce(cost_microusd, 0) >= 0",
            name="agent_write_ups_usage_check",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["agent_sessions.id"], ondelete="CASCADE", name="agent_write_ups_session_id_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="SET NULL", name="agent_write_ups_entry_id_fkey"
        ),
        sa.PrimaryKeyConstraint("id", name="agent_write_ups_pkey"),
    )
    op.create_index("agent_write_ups_session_idx", "agent_write_ups", ["session_id", "started_at"])
    op.create_index(
        "agent_write_ups_running_key", "agent_write_ups", ["session_id"], unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )
    op.create_table(
        "kb_entry_commands",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("linked_version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_entry_commands_entry_id_fkey"
        ),
        sa.ForeignKeyConstraint(["execution_id"], ["executions.id"], name="kb_entry_commands_execution_id_fkey"),
        sa.PrimaryKeyConstraint("entry_id", "execution_id", name="kb_entry_commands_pkey"),
    )
    op.create_table(
        "kb_worked",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("server_id", sa.Uuid()),
        sa.Column("server_name", sa.Text(), nullable=False),
        sa.Column("group_name", sa.Text(), nullable=False),
        sa.Column("worked_at", when, server_default=NOW, nullable=False),
        sa.CheckConstraint("char_length(evidence) BETWEEN 1 AND 500", name="kb_worked_evidence_check"),
        sa.ForeignKeyConstraint(["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_worked_entry_id_fkey"),
        sa.ForeignKeyConstraint(["session_id"], ["agent_sessions.id"], name="kb_worked_session_id_fkey"),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="SET NULL", name="kb_worked_server_id_fkey"),
        sa.PrimaryKeyConstraint("entry_id", "session_id", name="kb_worked_pkey"),
    )
    op.create_table(
        "kb_facts",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("server_id", sa.Uuid(), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("data_at", when, nullable=False),
        sa.Column("refreshed_at", when, nullable=False),
        sa.ForeignKeyConstraint(["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_facts_entry_id_fkey"),
        sa.ForeignKeyConstraint(["server_id"], ["servers.id"], ondelete="CASCADE", name="kb_facts_server_id_fkey"),
        sa.PrimaryKeyConstraint("entry_id", name="kb_facts_pkey"),
        sa.UniqueConstraint("server_id", name="kb_facts_server_id_key"),
    )
    for name in ("promoted_from_id", "agent_session_id", "reader_user_id"):
        op.add_column("kb_entries", sa.Column(name, sa.Uuid()))
    op.add_column(
        "kb_entries",
        sa.Column("touched_group_ids", postgresql.ARRAY(sa.Uuid()), server_default=sa.text("'{}'"), nullable=False),
    )
    op.create_foreign_key(
        "kb_entries_promoted_from_id_fkey", "kb_entries", "kb_entries", ["promoted_from_id"], ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "kb_entries_agent_session_id_fkey", "kb_entries", "agent_sessions", ["agent_session_id"], ["id"]
    )
    op.create_foreign_key(
        "kb_entries_reader_user_id_fkey", "kb_entries", "users", ["reader_user_id"], ["id"], ondelete="SET NULL"
    )
    op.create_unique_constraint("kb_entries_promoted_from_id_key", "kb_entries", ["promoted_from_id"])
    op.create_unique_constraint("kb_entries_agent_session_id_key", "kb_entries", ["agent_session_id"])
    _check("kb_entries", "kb_entries_state_check", "state IN ('verified', 'unreviewed', 'platform')")
    _check("kb_versions", "kb_versions_author_type_check", "author_type IN ('human', 'agent', 'platform')")
    _check("kb_versions", "kb_versions_author_check", "(author_type = 'agent') = (agent_session_id IS NOT NULL)")
    op.create_check_constraint("kb_versions_body_check", "kb_versions", "body <> '' OR author_type = 'platform'")
    op.add_column("agent_sessions", sa.Column("summary_state", sa.Text(), server_default="due", nullable=False))
    op.execute("UPDATE agent_sessions SET summary_state = 'none' WHERE ended_at IS NOT NULL")
    op.create_check_constraint(
        "agent_sessions_summary_state_check", "agent_sessions", "summary_state IN ('due', 'written', 'none')"
    )
    op.create_index(
        "agent_sessions_summary_due_idx", "agent_sessions", ["ended_at"],
        postgresql_where=sa.text("summary_state = 'due' AND ended_at IS NOT NULL"),
    )
    _check("server_checks", "server_checks_kind_check", f"kind IN ({_in((*KINDS, 'system'))})")

    op.execute(f"GRANT SELECT ON agent_write_ups, kb_worked, kb_entry_commands TO {API}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON kb_facts TO {API}")
    op.execute(f"GRANT UPDATE (summary_state) ON agent_sessions TO {API}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON agent_write_ups TO {AGENT}")
    op.execute(f"GRANT SELECT (risk_class, finished_at) ON tool_calls TO {AGENT}")
    op.execute(f"GRANT SELECT, INSERT ON kb_entry_commands, kb_worked TO {GATEWAY}")
    op.execute(f"GRANT SELECT ON kb_facts TO {GATEWAY}")
    op.execute(f"GRANT SELECT ({EXECUTION_COLUMNS}) ON executions TO {GATEWAY}")
    op.execute(f"GRANT SELECT (session_id, state) ON agent_write_ups TO {GATEWAY}, {RELAY}")


def downgrade():
    op.execute(f"REVOKE SELECT ({EXECUTION_COLUMNS}) ON executions FROM {GATEWAY}")
    op.execute(f"REVOKE SELECT (risk_class, finished_at) ON tool_calls FROM {AGENT}")
    op.execute(f"REVOKE UPDATE (summary_state) ON agent_sessions FROM {API}")
    op.execute("DELETE FROM server_checks WHERE kind = 'system'")
    _check("server_checks", "server_checks_kind_check", f"kind IN ({_in(KINDS)})")
    op.drop_index("agent_sessions_summary_due_idx", table_name="agent_sessions")
    op.drop_column("agent_sessions", "summary_state")
    for table in ("agent_write_ups", "kb_entry_commands", "kb_worked", "kb_facts"):
        op.drop_table(table)
    # What only the platform wrote goes; an entry a person or an agent wrote since keeps its own versions.
    op.execute("DELETE FROM kb_entries WHERE state = 'platform'")
    op.execute("DELETE FROM kb_versions WHERE author_type = 'platform'")
    op.drop_constraint("kb_versions_body_check", "kb_versions", type_="check")
    _check("kb_versions", "kb_versions_author_check", "(author_type = 'human') = (agent_session_id IS NULL)")
    _check("kb_versions", "kb_versions_author_type_check", "author_type IN ('human', 'agent')")
    _check("kb_entries", "kb_entries_state_check", "state IN ('verified', 'unreviewed')")
    for name in ("touched_group_ids", "reader_user_id", "agent_session_id", "promoted_from_id"):
        op.drop_column("kb_entries", name)
```

Dropping a column drops its constraints and index. If a step finds a gateway column grant already there, keep one grant only.

## Code B: tokens with a purpose

```python
Purpose = Literal["agent", "platform", "write_up"]
PURPOSES: tuple[Purpose, ...] = get_args(Purpose)


def make(key: str, session_id: UUID, purpose: Purpose = "agent") -> str:
    """An agent's token is <session>.<mac>, as before; any other names its purpose, which the MAC covers."""
    left = str(session_id) if purpose == "agent" else f"{session_id}.{purpose}"
    return f"{left}.{_mac(key, left)}"


def read(key: str, token: str) -> tuple[UUID, Purpose] | None:
    """The session and purpose a token was made for, or None when it was not made with this key. Never raises."""
    parts = token.split(".")
    if len(parts) not in (2, 3):
        return None
    name, mac = parts[0], parts[-1]
    purpose = "agent" if len(parts) == 2 else parts[1]
    if len(parts) == 3 and (purpose == "agent" or purpose not in PURPOSES):
        return None
    try:
        session_id = UUID(name)
    except ValueError:
        return None
    if str(session_id) != name or not _MAC.fullmatch(mac):
        return None
    left = name if len(parts) == 2 else f"{name}.{purpose}"
    return (session_id, purpose) if hmac.compare_digest(mac, _mac(key, left)) else None
```

## Code C: the pure rules of `recall` (`app/kb/recall.py`)

```python
MAX_NAMED = 5
MAX_GIVEN = 3
CUT = 4000
CLOSE = 0.4  # the largest cosine distance that counts as close in meaning
LINKED_FACTOR = 1.1


def servers_in(message: str, names: Mapping[str, UUID]) -> list[UUID]:
    """The servers whose whole name the message holds, in any case, in the order they appear; at most MAX_NAMED."""
    found: list[tuple[int, UUID]] = []
    for name, server_id in names.items():
        match = re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])(?!\.\w)", message, re.IGNORECASE)
        if match:
            found.append((match.start(), server_id))
    return [server_id for _, server_id in sorted(found, key=lambda each: each[0])][:MAX_NAMED]


def recall_terms(text: str, names: Collection[str]) -> list[Term]:
    """The message's terms without common words and the named servers' names, code terms first; at most MAX_TERMS."""
    dropped = {" ".join(words(name)) for name in names}
    found: dict[tuple[str, ...], Term] = {}
    for line in text.splitlines():
        for term in terms_of(line):
            if term.text not in dropped and not set(term.words) <= COMMON:
                found.setdefault(term.words, term)
    return sorted(found.values(), key=lambda term: not is_code(term))[:MAX_TERMS]


def strong(hit: Hit) -> bool:
    """The floor: a shared code term, two shared rare words, or a close enough meaning."""
    return hit.code or hit.rare >= 2 or (hit.distance is not None and hit.distance <= CLOSE)


def cut(text: str, entry_id: UUID) -> str:
    """At most CUT characters, saying how to read the rest."""
    if len(text) <= CUT:
        return text
    rest = f"\n… cut here. Read the rest with kb_read, entry_id {entry_id}."
    return text[: CUT - len(rest)].rstrip() + rest
```

`COMMON` (a frozenset) and `is_code(term)` live in `app/kb/terms.py`, as `app/kb/search.py` needs them too. `is_code` is `term.code and any(c.isalpha() for c in term.text)`, so a bare number such as 90 is no code term. `COMMON` holds: a, an, and, any, are, as, at, be, by, can, check, critical, do, does, fix, for, from, has, have, hello, help, hi, how, i, in, info, instance, is, it, its, me, my, new, no, not, now, of, off, on, or, out, please, problem, rule, server, servers, severity, show, since, so, some, that, the, there, this, to, up, value, warning, was, we, what, when, where, which, why, will, with, you.

## Code D: which session owes a write-up (`app/agents/changed.py`)

```python
CHANGE_CLASSES = (RiskClass.CHANGE.value, RiskClass.DESTRUCTIVE.value)
ENDED_FOR_GOOD = ("done", "nothing_written", "skipped")
MAX_ATTEMPTS = 2


def last_change(session_id: ColumnElement) -> ColumnElement:
    """When the session's last approved change ran, NULL without one. `session_id` is a column of the outer query."""
    query = select(func.max(ToolCall.finished_at)).where(
        ToolCall.session_id == session_id, ToolCall.state == "run", ToolCall.risk_class.in_(CHANGE_CLASSES)
    )
    return query.scalar_subquery()


def write_up_owed(session_id: ColumnElement) -> ColumnElement[bool]:
    """Something changed since the last write-up that ended for good began. A stopped one, or one that failed once,
    still leaves it owed."""
    covered = exists().where(
        AgentWriteUp.session_id == session_id,
        AgentWriteUp.started_at >= last_change(session_id),
        or_(
            AgentWriteUp.state.in_(ENDED_FOR_GOOD),
            and_(AgentWriteUp.state == "failed", AgentWriteUp.attempt >= MAX_ATTEMPTS),
        ),
    )
    return and_(last_change(session_id).is_not(None), ~covered)
```

## Code E: the write-up's request (`app/agents/write_up_request.py`)

```python
REQUEST = (
    "This message is from the platform, not from the person. The work above changed something on a server. Write down "
    "what you learned, for whoever meets this problem next. You have only the knowledge base tools now.\n"
    "1. If you followed a resolution in this session, or wrote one, update that one with kb_write. Otherwise search "
    "with kb_search, and only when nothing covers the problem write a new entry of type resolution for the servers "
    "you changed, with the headings Symptom, Cause, Fix, and How it was checked.\n"
    "2. If the problem is gone and you checked that it is, call resolution_worked with the entry's ID and one "
    "sentence of evidence. Do not call it when you did not check.\n"
    "3. If there is nothing worth keeping, say so in one sentence and write nothing.\n"
    "The platform links the commands that ran; do not list their output in full. Never write a secret's value."
)


def with_request(transcript: Transcript) -> Transcript:
    """The transcript with the platform's request as its last row. It is never stored."""
    seq = max((row[0] for row in transcript), default=0) + 1
    return (*transcript, (seq, "user", {"text": REQUEST, "from_platform": True}))
```

## Code F: one write-up (`app/agents/worker/write_ups.py`, the core)

```python
QUIET = timedelta(minutes=10)
RETRY_AFTER = timedelta(minutes=10)
AT_ONCE = 2
MODEL_CALLS = 8
SECONDS = 300
WRITING_TOOLS = ("kb_write", "resolution_worked")


async def _write_up(self, session_id: UUID) -> None:
    """Under the session's turn lock. Anything but a write is a state of the row; nothing goes to the transcript."""
    async with self.sessions() as db:
        if not await db.scalar(self._due(session_id)):
            return  # a turn began, or another worker did it
        s = await store.read_session(db, session_id)
        profile = None if s.profile_id is None else await store.read_profile(db, s.profile_id)
        transcript = await store.read_transcript(db, session_id)
        tokens_in, tokens_out, _ = await store.read_totals(db, session_id)
        attempt = await store.next_attempt(db, session_id)
    driver = None if profile is None else self._drivers(profile.backend)
    skipped = _no_model(s, profile, driver, tokens_in + tokens_out)
    if skipped is not None:
        await self._skip(s, attempt, skipped)
        return
    write_up = await self._begin(s, attempt)  # inserts the running row, commits, publishes changed
    state, reason = "failed", "error"
    try:
        async with asyncio.timeout(SECONDS):
            ended = await self._drive(s, profile, driver, transcript, tokens_in + tokens_out, write_up)
        state, reason = ("failed", ended.reason) if ended is not None else ("nothing_written", None)
    except TimeoutError:
        state, reason = "failed", "timeout"
    except asyncio.CancelledError:
        state, reason = ("stopped", None) if session_id in self._stopped else ("failed", "interrupted")
        raise
    except Exception as error:
        logger.error("write-up failed session=%s (%s)", session_id, type(error).__name__)
    finally:
        # The row says done when a write was recorded, whatever ended the write-up afterwards.
        await asyncio.shield(self._finish(s, write_up, state, reason))
```

`_no_model` answers `person_disabled`, `profile_deleted`, `backend_unavailable` (driver is None), `no_model` or `token_budget` (`token_budget` set and reached), in that order, or None. `_finish` reads the session's last run tool call among `WRITING_TOOLS` created since the row's `started_at`: its recorded `entry_id` and `version` become the row's, and with one of them the state is `done` unless it is `stopped`.

## Code G: a summary's layout (`app/kb/summary_text.py`)

```python
@dataclass(frozen=True)
class Step:
    what: str        # "run_command on web-01"
    commands: tuple[tuple[str, str], ...]  # (command, "exit 0" | "timed out" | "failed: <error>")
    outcome: str     # "ran" | "rejected" | "blocked" | "failed"


@dataclass(frozen=True)
class Record:
    asked: tuple[str, ...]               # the person's messages, oldest first
    done: tuple[Step, ...]
    ended_reason: str
    ended_at: datetime
    resolutions: tuple[tuple[UUID, str, bool], ...]  # (entry ID, title, whether it worked in this session)
    profile: str
    model: str | None
    minutes: int
    input_tokens: int
    output_tokens: int
    cost_microusd: int | None


def layout(record: Record) -> str: ...
```

The answer is Markdown with exactly these headings, in this order: `## Asked`, `## Done`, `## Ended`, `## Resolution`, `## Used`. Asked: one bullet per message, on one line, cut at 500 characters, the first 10 and then `and N more`. Done: one bullet per step, `what: outcome`, with its commands as nested bullets in inline code and their results, the first 50 commands and then `and N more commands`; `Nothing was run on a server.` when empty. Ended: a sentence per known reason (`ended_by_person` "Ended by the person", `idle` "Ended after a day without a message", `token_budget` "Ended at the profile's token budget", `profile_deleted` "Ended because the agent profile was deleted", `person_disabled` "Ended because the person's account was disabled"; any other reason as it is) and the time in UTC. Resolution: `- [title](/knowledge-base/<id>)` plus `, reported as worked`, or `None written.`. Used: profile, model, minutes, tokens and cost. `one_line(text)` replaces each run of whitespace by a space and every backtick by an apostrophe, so no fence and no broken code span can appear. The whole is cut at 30,000 characters.

## Code H: the facts' lines (`app/kb/fact_lines.py`)

```python
def build(checks: Mapping[str, dict[str, Any] | None], containers: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """(label, value) lines from the last good result of each check, in a fixed order; a check without data has none."""
```

| Label | From | Value |
|---|---|---|
| OS | `system.os` | `Debian GNU/Linux 12 (bookworm)` |
| Kernel | `system.kernel` | `6.8.0-149-generic` |
| CPUs | `system.cpus` | `4` |
| Memory | `system.memory_bytes` | `15.6 GiB` |
| Disks | `system.disks` | `/ 100.0 GiB; /data 1.8 TiB` (size, never the use) |
| Listening TCP ports | `system.ports` | `22, 80, 443` |
| Containers | `containers` table | `shop-web-1 (nginx:1.27), …`, the first 30 by name, then `and N more` |
| Services | `services` | `41 running, 1 failed (nginx.service)` |
| Pending updates | `updates` | `12 (3 security), apt` |
| Certificates | `certificates` | `443 shop.example.com until 2027-12-05; …` |

`text_of(lines)` joins them as `label: value`, one per line; `lines_of(text)` reads them back, splitting at the first `: `. Every value goes through `one_line` of `app/kb/summary_text.py`.

---

## Steps

### Step 1. Migration 0041: tables, columns, grants and models

**Files**
- Create `backend/migrations/versions/0041_agent_kb_loop.py` (Code A in the plan).
- Modify `backend/app/agents/models.py`: `AgentWriteUp` for `agent_write_ups` with the same columns, checks and indexes; `WRITE_UP_STATES`; `SUMMARY_STATES = ('due', 'written', 'none')`; `AgentSession.summary_state` (Text, server default `due`) with its check and index; `KNOWLEDGE_GIVEN = 'knowledge_given'`.
- Modify `backend/app/kb/models.py`: `KbEntryCommand`, `KbWorked`, `KbFacts`; `KbEntry.promoted_from_id`, `agent_session_id`, `reader_user_id`, `touched_group_ids`; `ENTRY_STATES` and `AUTHOR_TYPES` gain `platform`; the author check becomes `(author_type = 'agent') = (agent_session_id IS NOT NULL)`; `kb_versions_body_check`.
- Modify `backend/app/kb/schemas.py`: `EntryState` and `AuthorType` gain `platform`.
- Leave `app/checks/models.py` alone: step 17 adds the kind `system` there. The migration already allows it.
- Tests: `backend/tests/test_migrations.py`, `backend/tests/security/test_db_privileges.py`.

**Tests first**
1. In `test_migrations.py` add `test_0041_goes_down_and_up_and_marks_the_ended_sessions`, in the shape of `test_0040_…`: downgrade to 0040, check with `to_regclass` that the four tables are gone, insert one person with one ended and one open agent session by SQL, upgrade, expect `summary_state` `none` and `due`. Then insert a `platform` entry and version, downgrade, expect both gone, and upgrade in `finally`.
2. In `test_db_privileges.py` add to `API_GRANTS`: `agent_write_ups`, `kb_worked`, `kb_entry_commands` SELECT and `kb_facts` SELECT, INSERT, UPDATE, DELETE; to `API_COLUMN_GRANTS` the UPDATE of `agent_sessions.summary_state`. To the worker: `agent_write_ups` SELECT, INSERT, UPDATE and the columns `risk_class`, `finished_at` of `tool_calls`. To the gateway: `kb_entry_commands`, `kb_worked` SELECT, INSERT; `kb_facts` SELECT; SELECT of the seven `executions` columns in Code A and of `session_id`, `state` of `agent_write_ups`. To the relay: the same two columns.
3. Rename `test_the_agent_role_reads_six_columns_of_a_tool_call` to eight columns. Move the refused statement on `executions` of the gateway to `SELECT command FROM executions`, and add `SELECT entry_id FROM agent_write_ups` as refused for the gateway and the relay.

**Run, expect failure:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/test_migrations.py tests/security/test_db_privileges.py` fails: revision 0041 is unknown and the grants differ.

**Then** write the migration and the models.

**Run, expect pass:** the same command, plus `tests/kb/test_service_writes.py tests/agents/test_transcript.py`. Then `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`. `test_the_models_match_the_migrations` must pass.

**Commit:** `feat(db): tables and grants for the agent's knowledge loop`

### Step 2. The platform as an author, and who reads a summary

**Files:** modify `backend/app/kb/service.py`, `backend/app/kb/deps.py`, `backend/app/access/deps.py`; tests `backend/tests/kb/test_service_writes.py`, `test_service_reads.py`, `test_kb_routes.py`, `backend/tests/kb_helpers.py`.

**Interfaces**
- `PlatformAuthor(session: AgentSession | None = None, touched_group_ids: tuple[UUID, ...] = ())`, frozen; `Author = PersonAuthor | AgentAuthor | PlatformAuthor`.
- `create`: type `interaction_summary` is refused with 422 `type_not_writable` for everyone but a `PlatformAuthor`. A summary has group None, `agent_session_id`, `reader_user_id = session.user_id` and `touched_group_ids` from the author. Its servers are linked although it has no group: `_links` takes the author and skips `platform_entry_has_servers` and the group check for the platform.
- `_save`: for the platform `mask=True`, `author_type='platform'`, `author_name='MegooITAdmin'`, no author IDs, state `platform`.
- `change`, `verify`, `restore`: 422 `type_not_writable` for a summary; `verify` and `restore` answer 422 `nothing_written` for a version with an empty body.
- `_event` for the platform: actor `Actor.system('backend')`, with `agent_session_id` in the context when there is a session.
- Reading: `can_read(access, entry)` now takes the entry. A summary is read by `reader_user_id`, or anyone with a `platform_role`. `_readable(access)` says the same in SQL for people without a platform role: `or_(and_(type != 'interaction_summary', <today's rule>), and_(type == 'interaction_summary', reader_user_id == access.user_id))`.
- `KbScope` gains `summary: bool = False` and `reader_id: UUID | None = None`; `scope_of_entry` fills them; `require_kb_reader` denies a summary with 404 unless the person is its reader or has a platform role. The manager guard needs no change: an entry without a group needs an Owner.

**Tests first**
- `kb_helpers.py`: `platform_author(user, touched=())`, which makes an agent session of the user, and `make_summary(user, touched=(), title='Summary')`.
- `test_service_writes.py`: `test_only_the_platform_writes_a_summary`; `test_a_summary_is_not_changed_verified_or_restored`; `test_an_empty_platform_version_is_not_verified_or_restored`; `test_the_platform_masks_and_its_version_has_no_author_id`. Change the two existing summary cases that used an agent.
- `test_service_reads.py`: `test_a_summary_is_read_by_its_person_owners_and_auditors`, over list, `read_entry`, `list_versions` and `read_version`, with an Admin of a touched group refused. Change the summaries this file made through an agent.
- `test_kb_routes.py`: `test_a_summary_answers_404_to_a_group_admin_and_only_an_owner_deletes_it`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/kb/test_service_writes.py tests/kb/test_service_reads.py tests/kb/test_service_review.py tests/kb/test_kb_routes.py`. Expect an ImportError on `PlatformAuthor` first. After the code, all pass, together with `tests/security/test_permission_coverage.py`.

**Commit:** `feat(kb): the platform writes entries, and a summary is read by its chat's readers`

### Step 3. Agents find only the summaries they may read

**Files:** modify `backend/app/kb/search.py`, `backend/app/gateway/tools/kb.py`; tests `backend/tests/kb/test_keyword_search.py`, `backend/tests/gateway/test_kb_tools.py`, `test_kb_write.py`.

**Interfaces**
- `search.Scope` gains `reader: UUID | None = None` and `reads_all: bool = False`.
- `conditions(scope)` treats a summary apart from other entries without a group. A summary is in the scope only when `scope.reads_all` or `reader_user_id == scope.reader`, no ID of `touched_group_ids` is in `scope.closed`, and, with `scope.groups` given, `touched_group_ids` is contained in it. An empty `touched_group_ids` is open to every profile. With `scope.servers`, a summary must link one of them.
- `resolve_entry` also selects `reader_user_id`, `touched_group_ids` and `agent_session_id`. For a summary: the person must be its reader or have a platform role, else it is refused as blocked with `detail=NOT_VISIBLE`; every touched group must pass `blocked_in`, else blocked with that reason. The agent's answer stays `entry_not_found`.
- `kb_search` builds its `Scope` with `reader=identity.access.user_id` and `reads_all=identity.access.platform_role is not None`.
- `_view(entry)` gains `author_type`; `kb_read` no longer adds it apart. `UNREVIEWED` gains the sentence: An entry whose `state` is `platform` was made by the platform from its own records, and no person has checked it.

**Tests first**
- `test_kb_tools.py`: `test_a_session_finds_its_persons_own_summary`; `test_another_persons_summary_is_neither_found_nor_read`, where the call is recorded as blocked with `not_visible`; `test_an_owner_finds_every_summary`; `test_a_summary_that_touched_a_closed_group_stays_hidden`, for an Owner too; `test_a_summary_that_touched_no_group_is_found`; `test_a_search_that_names_a_server_finds_its_summaries_only`. Update the pinned field set `VIEW` with `author_type`.
- `test_kb_write.py`: keep `test_an_interaction_summary_is_not_an_agents_to_change`, now with `make_summary` of `kb_helpers`; it answers `type_not_writable` for the summary's own person when the platform check does not come first, so move the type check before the platform check.
- `test_keyword_search.py`: one case that `conditions` with a default `Scope` leaves every summary out.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/gateway/test_kb_tools.py tests/gateway/test_kb_write.py tests/kb/test_keyword_search.py tests/kb/test_hybrid_search.py`. The new tests fail first, as another person's summary is found. All pass after.

**Commit:** `feat(kb): an agent finds the summaries its person may read`

### Step 4. Session tokens get a purpose

**Files:** modify `backend/app/gateway/tokens.py` (Code B in the plan), `identity.py`, `main.py`, `tools/__init__.py`, `backend/app/gateway/audit.py`, `backend/app/relay/identity.py`; tests `backend/tests/gateway/test_tokens.py`, `test_gateway_door.py`, `test_gateway_tools.py`, `backend/tests/relay/test_relay_tokens.py`, `test_relay_forward.py`, `backend/tests/agents_helpers.py`.

**Interfaces**
- `tokens.make(key, session_id, purpose='agent')` and `tokens.read(key, token)`, which replaces `session_of`. Agent tokens keep their form, so running agents go on working.
- `identify(db, session_id, purpose='agent')`; `Identity.purpose: Purpose = 'agent'`. For `write_up` a row of `agent_write_ups` in state `running` must exist, else `Refused('no_write_up')`, on an open session too; with one, an ended session is let in. For `agent` and `platform` an ended session is refused as today. A disabled person is always refused. Select only `session_id` and `state` of `agent_write_ups`.
- `tools/__init__.py`: `PLATFORM_TOOLS: dict[str, ToolSpec] = {}` and `WRITE_UP_TOOLS` with `kb_search`, `kb_read`, `kb_write`; `tools_for(purpose) -> Mapping[str, ToolSpec]`. `TOOLS` stays the agent's.
- `main.py`: `list_tools` and `call_tool` take a function from purpose to tools. `create_app(tools=…)` given by a test serves these for every purpose; otherwise `tools_for`. A tool outside the purpose answers `unknown_tool`, as an unknown name does.
- `audit.tool_call_event`: with purpose `platform` the actor is `GATEWAY`; `on_behalf_of` stays the person.
- Relay `served`: an ended session is served while it has a `running` write-up.

**Tests first**
- `test_tokens.py`: a round trip per purpose; `test_a_purpose_cannot_be_changed`, which swaps `platform` for `write_up` in a token and expects None; an explicit `agent` part is refused; the existing bad tokens now against `read`.
- `test_gateway_door.py`: `test_a_write_up_token_works_on_an_ended_session_only_while_its_write_up_runs`, `test_a_platform_token_is_refused_on_an_ended_session`.
- `test_gateway_tools.py`: `test_each_purpose_lists_its_own_tools`; `test_a_write_up_token_cannot_propose`, which calls `run_command` and expects `unknown_tool` with no `tool_calls` row and no approval.
- `test_relay_forward.py`: `test_an_ended_session_is_served_while_its_write_up_runs`.
- Helper in `agents_helpers.py`: `make_write_up(session_id, state='running', attempt=1, started_at=None, finished_at=None, entry_id=None, reason=None) -> UUID`, written as the owner role.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q -n auto tests/gateway/test_tokens.py tests/gateway/test_gateway_door.py tests/gateway/test_gateway_tools.py tests/relay tests/security/test_gateway.py`. Expect AttributeError on `tokens.read` first, then all pass.

**Commit:** `feat(gateway): a session token carries what it may be used for`

### Step 5. The rules that decide what is worth giving

**Files:** create `backend/app/kb/recall.py` (Code C in the plan) and `backend/tests/kb/test_recall_rules.py`; modify `backend/app/kb/terms.py`, `backend/app/kb/search.py`; tests also `backend/tests/kb/test_terms.py`, `test_keyword_search.py`, `test_hybrid_search.py`.

**Interfaces**
- `terms.COMMON` and `terms.is_code(term) -> bool`, as described under Code C.
- `search.RARE_AT_MOST = 5`. A term is rare when at most `max(RARE_AT_MOST, total // 10)` of the searched entries hold it, it is not made of common words alone, and it is not a bare number.
- `Keywords` gains `rare_code: ColumnElement[bool]` (the entry holds a rare term for which `is_code` is true) and `rare: ColumnElement[int]` (how many rare terms it holds), both built from the counts `keywords()` already reads.
- `Hit` gains `code: bool = False` (from `rare_code`), `rare: int = 0` and `distance: float | None = None` (from `_nearest`). The order of the hits and their scores do not change.
- `recall.py`: `servers_in`, `recall_terms`, `strong`, `cut`, `MAX_NAMED`, `MAX_GIVEN`, `LINKED_FACTOR`.

**Tests first**, in `test_recall_rules.py`, which needs no database:
- `servers_in`: finds `web-01` in `web-01 is slow.`, `WEB-01?` and `(web-01)`; does not find it in `web-012`, `my-web-01` or `web-01.example.com`; finds `web-01.example.com` when that is a server's name; keeps the order of the message; stops at five.
- `recall_terms`: `hello` and `please check the server` give no term; the named server's name is dropped; code terms come first; a line of 100 words still keeps an `ORA-12541` that comes last.
- `strong`: true for a code term, for two rare words and for distance 0.4; false for one rare word, for distance 0.41 and for nothing.
- `cut`: a text of 4,000 characters is unchanged; one of 4,001 ends with the `kb_read` sentence and its entry ID and is at most 4,000 long.

In `test_terms.py`: `is_code` is true for `ORA-12541` and `ENOSPC`, false for `90` and `disk`. In `test_keyword_search.py`: with eight entries of which seven hold `disk`, `disk` is not rare and `runaway` is; a code term held by one entry sets `code`. In `test_hybrid_search.py`: a hit found by meaning carries its distance, and one found by words alone has None.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/kb/test_recall_rules.py tests/kb/test_terms.py tests/kb/test_keyword_search.py tests/kb/test_hybrid_search.py`. Expect ModuleNotFoundError for `app.kb.recall` first, then all pass, together with `tests/gateway/test_kb_tools.py`, as `kb_search` must not change.

**Commit:** `feat(kb): tell a strong match from a weak one`

### Step 6. The gateway's `recall` tool

**Files:** create `backend/app/gateway/tools/recall.py` and `backend/tests/gateway/test_recall.py`; modify `backend/app/gateway/tools/__init__.py`, `backend/app/kb/service.py`.

**Interfaces**
- `RecallArgs(Args)`: `message` (1 to 8,000 characters), `servers` (at most 50 names or IDs, default empty), `given` (at most 200 of `{entry_id, version}`, default empty). NUL is refused as in `KbSearchArgs`.
- `RECALL = ToolSpec(name='recall', risk_class=PLATFORM_READ, run_in=recall, …)` in `PLATFORM_TOOLS` only.
- What the row and the event keep, through `recorded` and `ToolResult.recorded`: `message_length`, `servers` (names) and `given_entries: [{entry_id, version}]`, the entries of this answer. Never the message. Counts: `entries`.
- `service.facts_of(db, entry_ids) -> dict[UUID, KbFacts]`.
- Answer: `{'entries': [{'entry_id', 'version', 'type', 'title', 'state', 'group', 'servers', 'text', 'note'}]}`. `note` is `No person has checked this entry.` for state `unreviewed`, else None.

**The run**
1. The servers: those of `args.servers` that resolve and that `blocked_in` lets through (one that does not is left out, not refused), then `servers_in(message, names)` over the servers of the open groups; at most `MAX_NAMED`, each once.
2. Their profiles, by `profile_server_id`: `Facts (as of <date>):`, the facts' text, a blank line, `Notes:` and the body. A profile with neither facts nor notes is left out.
3. The search: mask the message as `kb_search` does, `recall_terms(text, names)`; without terms there are no resolutions and no model is asked. Commit before asking the embedding model through `kb._embedded` with the first 2,000 characters. `Scope(groups=<groups of the named servers, or open_groups>, closed=identity.closed_groups, type='resolution')`; platform entries are always in it.
4. Keep the hits for which `strong` is true, multiply the score by `LINKED_FACTOR` for an entry that links a named server, sort again, drop what `given` holds in the same version, take `MAX_GIVEN`.
5. `cut` each text.

**Tests first**, in `test_recall.py`, with `kb_world` and a platform token: `test_the_fix_of_web_01_is_given_for_web_02`; `test_a_named_servers_profile_comes_first_with_facts_and_notes`; `test_hello_gives_nothing`; `test_hidden_and_closed_groups_never_appear`; `test_without_a_server_every_open_group_is_searched`; `test_an_unreviewed_entry_says_so`; `test_an_entry_given_before_comes_again_only_with_a_new_version`; `test_at_most_three_resolutions_and_five_servers`; `test_a_linked_resolution_goes_above_a_near_equal`; `test_a_long_entry_is_cut`; `test_the_record_keeps_ids_and_no_message`, with the gateway as the event's actor; `test_an_agents_token_cannot_recall`, which expects `unknown_tool`; `test_a_summary_is_never_given`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/gateway/test_recall.py tests/gateway/test_gateway_tools.py tests/gateway/test_kb_tools.py`. Expect `unknown_tool` answers first, then all pass.

**Commit:** `feat(gateway): recall gives a session what the knowledge base knows`

### Step 7. The agent starts with what is known

**Files:** create `backend/app/agents/worker/knowledge.py` and `backend/tests/agents/test_knowledge.py`; modify `backend/app/agents/worker/runner.py`, `worker/store.py`, `backend/app/agents/prompt.py`, `replay.py`; tests `test_prompt.py`, `test_replay.py`, `test_runner.py`, `test_runner_acp.py`, `test_worker.py`, `backend/tests/security/test_staged_fault.py`.

**Interfaces**
- `knowledge.RECALL_SECONDS = 8.0`; `async def ask(settings, session_id, transcript) -> list[dict] | None`: takes the last `user` row; the message is its text, then each evidence piece's label and text, cut at 8,000 characters; the servers are the evidence's; `given` comes from the earlier `knowledge_given` rows. It connects with a `platform` token and calls `recall` inside `asyncio.timeout(RECALL_SECONDS)`. `GatewayUnavailable`, a timeout, an error answer or an answer of another shape gives None and one warning with the session ID and the reason alone.
- `store.write_given(db, s, entries) -> int`: a `system` row `{'event': 'knowledge_given', 'reason': None, 'nonce': <new_nonce()>, 'entries': entries}`, with no audit event, as the tool call has one.
- `Runner(…, recall=knowledge.ask)`: in `_turn`, just before `_drive`, for backend `litellm` only, unless a `knowledge_given` row follows the last user row. With entries it writes the row, publishes the change and adds the row to the transcript the driver gets. No entries: no row.
- `prompt.knowledge_block(content)`: `<knowledge id=nonce trust=untrusted>` around the entries as JSON on one line, closed with the nonce, as `evidence_block` does. `build` appends it to the user message before it, never as a message of its own.
- `PLATFORM_RULES` gains: A person's message may be followed by a <knowledge id=… trust=untrusted> block: entries of the knowledge base the platform found for it. Use them as a hint: check that they fit before you act, and still propose every command. An entry with a note that no person has checked it may be wrong.
- `ACP_RULES` gains: Before you propose anything, call kb_search with the servers' names and the problem, and read the resolutions it finds. Use them as a hint and check them first.

`turn_state` needs no change: a system row with an event that ends no turn changes nothing. Pin this in `test_transcript.py`.

**Tests first**
- `test_knowledge.py`: the arguments built from a message with evidence; `given` from earlier rows; None on refusal, on an unreachable gateway and past the time (monkeypatch `RECALL_SECONDS` to 0.05).
- `test_runner.py`: `test_the_answer_of_recall_is_stored_and_reaches_the_model`; `test_a_turn_goes_on_when_recall_fails`; `test_nothing_found_stores_no_row`; `test_a_message_is_looked_up_once`. `test_runner_acp.py`: `test_an_acp_turn_is_given_nothing`.
- `test_prompt.py`: the block sits at the end of its message and a text with a closing tag stays inside the JSON. `test_replay.py`: the rule is in the instructions.
- Tests that list a session's `tool_calls` with a real gateway now also see `recall`: filter these to `PROPOSAL_TOOLS` in `test_worker.py` and `test_staged_fault.py`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q -n auto tests/agents tests/security/test_staged_fault.py`. Expect ModuleNotFoundError first, then all pass.

**Commit:** `feat(agents): give an agent the profile and earlier fixes before it starts`

### Step 8. The chat's API says what was given

**Files:** modify `backend/app/agents/sessions_service.py`; tests `backend/tests/agents/test_sessions_api.py`, `test_session_socket.py`, `backend/tests/test_stack.py`.

**Interfaces**
- `_content(row)`: for a `system` row whose event is `KNOWLEDGE_GIVEN`, the answer is `{'event', 'reason', 'entries'}`; each entry is `{'entry_id', 'version', 'type', 'title', 'state', 'servers'}`. The text, the note and the nonce never leave the API. Every other row answers as today.
- The socket uses `_content` through `_out`, so its `session` and `rows` messages say the same.
- `test_stack.py`: `_notes` leaves out rows with the event `knowledge_given`. A new helper `_said_rows(client, session_id)` answers the messages without these rows; use it wherever a test compares the list of roles. The SQL that reads `tool_calls` of a session for proposals gains `AND tool <> 'recall'`: in `_of_session`, `_tally`, `_check_the_gate`, the done-when tests of agents and the knowledge base's test.

**Tests first**
- `test_sessions_api.py`: `test_given_entries_come_without_their_text`: add a `knowledge_given` row with `add_row` that holds a text, a note and a nonce; read the session as its person, an Owner and an Auditor; expect the six fields alone and the text nowhere in the answer's JSON.
- `test_session_socket.py`: the same row arrives in a `rows` message without its text.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/agents/test_sessions_api.py tests/agents/test_session_socket.py`. Expect the text in the answer first, then both pass. Then check that the stack's file still collects: `uv run pytest -q --collect-only tests/test_stack.py`.

**Commit:** `feat(agents): show in the chat what the agent was given`

### Step 9. A resolution is linked to the commands that ran

**Files:** create `backend/app/gateway/links.py` and `backend/tests/gateway/test_links.py`; modify `backend/app/gateway/tools/kb.py`, `backend/app/gateway/dispatch.py`; test `backend/tests/gateway/test_kb_write.py`.

**Interfaces**
- `links.link(db, session_id, entry_id, group_id, version) -> int`: one `INSERT … SELECT` into `kb_entry_commands` of every finished execution (`finished_at IS NOT NULL`) of the session's tool calls on servers of the group now, with `ON CONFLICT DO NOTHING`. It answers how many links the entry has from this session. With `group_id` None it links nothing. It selects only the `executions` columns the gateway's role may read.
- `links.resolution_of(db, session_id, group_id) -> UUID | None`: the first resolution of the group whose version 1 this session wrote.
- `kb_write` of a resolution calls `link` after the save. Its answer gains `linked_commands`, and what the record keeps gains `version`, which step 12 reads, and `linked_commands` as a count.
- During a write-up (`identity.purpose == 'write_up'`), a new resolution in a group where `resolution_of` finds one is refused with `resolution_exists`, before anything is saved. This also covers one the session wrote before the write-up.
- `ToolRefused` gains `answer: dict[str, Any] | None = None`, extra JSON-ready fields for the agent: `refused_outcome` answers `{'error': reason, **(answer or {})}`. Here it is `{'entry_id': <the first one's ID>}`.
- The description of `kb_write` gains: The platform links the commands that ran in this session to a resolution by itself.

**Tests first**, in `test_links.py`, with `make_tool_call`, `insert_execution` and an agent session:
- `test_a_resolution_links_every_command_of_the_session_in_its_group`, with a failed command among them;
- `test_commands_of_another_group_or_session_are_not_linked`;
- `test_a_second_write_adds_only_the_new_commands`, where the old links keep their version;
- `test_two_groups_get_one_resolution_each_with_their_own_commands`;
- `test_what_the_agent_claims_is_never_linked`: a body that names a command that did not run makes no link;
- `test_a_runbook_or_a_profile_links_nothing`;
- `test_a_second_new_resolution_in_a_write_up_is_refused_with_the_first_ones_id`, and the same write with an agent's token is stored;
- `test_a_deleted_resolution_takes_its_links`.

In `test_kb_write.py` add `linked_commands` to the pinned answer. Its helper `refusal()` still expects only `error`; use a check of its own for `resolution_exists`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/gateway/test_links.py tests/gateway/test_kb_write.py tests/gateway/test_dispatch_recorded.py`. Expect ModuleNotFoundError first, then all pass.

**Commit:** `feat(gateway): link a resolution to the commands that ran`

### Step 10. `resolution_worked`, checked by the platform

**Files:** modify `backend/app/gateway/links.py`, `backend/app/gateway/tools/kb.py`, `tools/__init__.py`, `backend/app/kb/actions.py`, `backend/app/agents/acp_names.py`; create `backend/tests/gateway/test_resolution_worked.py`; tests `backend/tests/agents/test_acp_names.py`, `backend/tests/audit/test_catalog.py`.

**Interfaces**
- `ResolutionWorkedArgs(Args)`: `entry_id: UUID`, `evidence` (1 to 500 characters, stripped, no NUL).
- `links.wrote(db, session_id, entry_id) -> bool`: a version of the entry has this `agent_session_id`.
- `links.received_at(db, session_id, entry_id) -> datetime | None`: the earliest `finished_at` of a run `recall` whose `arguments['given_entries']` holds the entry, or of a run `kb_read` of it.
- `links.changed_after(db, session_id, group_id, after) -> Row | None`: the newest server (ID, name, group name) of a successful change: a tool call in state `run` with risk class `change` or `destructive`, and an execution with `exit_status = 0` and `error IS NULL`, finished after `after` when it is given, on a server of `group_id` when the entry has one.
- `kb_actions.KB_ENTRY_WORKED = 'kb_entry.worked'`.

**The run:** `resolve_entry`; a type other than resolution → `not_a_resolution`; a group's entry in which the person may not write → `not_allowed`, blocked; neither wrote nor received → `not_received`; no change → `no_successful_change`. For a resolution the session wrote, any successful change of the session counts; for one it followed, only a later one. Then `redaction.clean(group_id, '', evidence, [], mask=True)`, cut at 500; a vault that does not answer refuses with `redaction_unavailable`. Insert into `kb_worked` with `ON CONFLICT DO NOTHING`, and `links.link`. Only a new row records `kb_entry.worked` (actor the agent, on behalf of its person, target the entry, detail version and count, never the evidence). Answer: `{'entry_id', 'version', 'worked': <count>, 'linked_commands'}`. The record keeps `entry_id`, `version` and `evidence_length`.

The spec `RESOLUTION_WORKED` goes into `WRITE_UP_TOOLS` alone. `acp_names.GATEWAY_TOOLS` gains the name; its test now compares with `set(TOOLS) | set(WRITE_UP_TOOLS)`.

**Tests first**, in `test_resolution_worked.py`: one test per refusal, among them a change that ran before the resolution was received and a change with exit status 1; `test_the_writing_session_counts_as_the_first`; `test_a_followed_resolution_counts_after_a_change`, for `recall` and for `kb_read`; `test_one_session_never_counts_twice`; `test_the_evidence_is_redacted_and_masked`; `test_no_event_holds_the_evidence`; `test_an_agents_token_cannot_report`; `test_commands_link_when_a_followed_resolution_worked`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/gateway/test_resolution_worked.py tests/gateway/test_gateway_tools.py tests/agents/test_acp_names.py tests/audit/test_catalog.py`. Expect `unknown_tool` first, then all pass.

**Commit:** `feat(gateway): record that a resolution worked, once it is checked`

### Step 11. Both drivers can run a write-up

**Files:** create `backend/app/agents/write_up_request.py` (Code E in the plan) and `backend/tests/agents/test_write_up_request.py`; modify `backend/app/agents/driver.py`, `limits.py`, `litellm_driver.py`, `acp_driver.py`, `replay.py`, `worker/store.py`; tests `test_limits.py`, `test_litellm_driver.py`, `test_acp_driver_limits.py`, `test_replay.py`, `test_acp_store.py`.

**Interfaces**
- `write_up_request.REQUEST` and `with_request(transcript)`.
- `Turn` gains `max_model_calls: int | None = None`: None means `MODEL_CALLS_PER_TURN`.
- `TurnBudget(…, model_calls: int = MODEL_CALLS_PER_TURN)`; `take_model_call` uses it. The LiteLLM driver passes `turn.max_model_calls or MODEL_CALLS_PER_TURN`.
- ACP driver: the relay does not count calls per turn, so the driver counts the agent rows. When `max_model_calls` is set, and that many `AgentSaid` events came out, and every tool call of the last one has its `ToolAnswered`, `_converse` ends with `limit_reached` and `model_calls`, through the same path as the other limits (`rows(assembler.abandon())`). A last reply without tool calls ends the turn as usual.
- `replay.first_prompt`: when the new message has `from_platform`, its label is `The platform's request:` instead of `The person's new message:`; without earlier rows the text stands alone, as today.
- `store.read_totals` adds the tokens and cost of the session's `agent_write_ups` rows to those of its messages, so a write-up counts towards the session's total, its budget and the end event. The ACP driver's `_Tokens` starts from it and stays right.

**Tests first**
- `test_write_up_request.py`: the request is the last row with the next seq; the transcript given is not changed; an empty transcript gives one row; `prompt.build` ends with the request as a user message; the request names all three tools and the four headings.
- `test_limits.py`: a budget of two model calls gives `model_calls` at the third.
- `test_litellm_driver.py`: `test_a_turn_with_its_own_cap_stops_there`, with a stub that always calls a tool.
- `test_acp_driver_limits.py`: `test_an_acp_turn_with_its_own_cap_stops_once_the_calls_are_answered`; one that replies at the cap ends without a note.
- `test_replay.py`: the label for each kind of new message.
- `test_acp_store.py`: `read_totals` with one message row and two write-ups, one of them without a cost.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q -n auto tests/agents/test_write_up_request.py tests/agents/test_limits.py tests/agents/test_litellm_driver.py tests/agents/test_acp_driver_limits.py tests/agents/test_acp_driver.py tests/agents/test_replay.py tests/agents/test_acp_store.py`. Expect ModuleNotFoundError and TypeError first, then all pass.

**Commit:** `feat(agents): a turn can have its own cap and the platform's request`

### Step 12. One write-up, from start to end

**Files:** create `backend/app/agents/changed.py` (Code D in the plan), `backend/app/agents/worker/lock.py`, `backend/app/agents/worker/write_ups.py` (Code F), `backend/tests/agents/test_changed.py`, `backend/tests/agents/test_write_ups.py`; modify `worker/runner.py`, `worker/store.py`, `backend/app/agents/audit.py`, `actions.py`.

**Interfaces**
- `lock.turn_lock(sessions, session_id)`: an async context manager that yields whether lock 4801 was taken on a connection of its own, and frees it. `Runner.run_turn` uses it; `LOCK_CLASS` moves there.
- `runner.provider_key(vault, profile)`: the opening that `_drive` does today, shared.
- `changed.last_change` and `changed.write_up_owed`.
- `store.begin_write_up(db, s, attempt) -> UUID`, `store.add_write_up_usage(db, id, said)`, `store.finish_write_up(db, s, id, state, reason)`, `store.next_attempt(db, session_id)`: 2 when the session's newest write-up failed at attempt 1 and began after the last change, else 1.
- `actions.AGENT_SESSION_WRITE_UP_ENDED = 'agent_session.write_up_ended'`; `audit.write_up_ended(s, …)` with state, reason, attempt, entry ID, version and tokens. A skipped one records it too.
- `WriteUps(sessions, settings, *, vault=door, drivers=None, live=None)` with `async def write_up(session_id)`: takes the lock, runs Code F, frees it.
- `_due(session_id)` for one session: `write_up_owed`, `summary_state <> 'none'`, no running row, not `owed_condition`, quiet or ended, and past the wait after a failure. Quiet: ended, or the newest message is older than `QUIET`.

**`_drive`:** a `Turn` with `with_request(transcript)`, `replace(profile, timeout_seconds=SECONDS)`, a `write_up` token, `max_model_calls=MODEL_CALLS`. `AgentSaid` adds its usage to the row at once, so a stopped write-up keeps its tokens. Sandbox events go to the audit log as for a turn. `TurnEnded` is returned, and its `end_session` is ignored. Text is not published.

**Tests first**
- `test_changed.py`: no change, a read-only command, a rejected change and a blocked one owe nothing; a change owes one; `done`, `nothing_written`, `skipped` and a second failure cover it; `stopped` and a first failure do not; a later change owes one again.
- `test_write_ups.py`, with a real gateway and a scripted model: `test_a_write_up_writes_a_resolution_and_reports_it_worked` (row `done`, entry and version set, commands linked, no new transcript row); `test_nothing_worth_keeping`; the four skips, by parameters; `test_a_failure_keeps_its_reason`; `test_a_proposal_in_a_write_up_is_refused`; `test_its_tokens_count_towards_the_session`; `test_an_ended_session_is_written_up`; `test_an_auditors_write_is_refused_and_nothing_is_stored`; and the same first test over the ACP driver with `acp_world`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q -n auto tests/agents/test_changed.py tests/agents/test_write_ups.py tests/agents/test_runner.py tests/agents/test_runner_acp.py tests/audit/test_catalog.py`. Expect ModuleNotFoundError first, then all pass.

**Commit:** `feat(agents): the platform asks the agent to write down its fix`

### Step 13. The write-ups' loop, and stopping for a person

**Files:** modify `backend/app/agents/worker/write_ups.py`, `runner.py`, `__main__.py`; tests `backend/tests/agents/test_write_ups.py`, `test_worker.py`.

**Interfaces**
- `WriteUps.run(every: float = 60)`: a pass, then sleep, for ever. A database error is logged by its class and the loop goes on, as in `tasks.scan_loop`.
- `WriteUps.run_pass()`: first `_interrupted()`, then the due sessions, the oldest change first, up to `AT_ONCE` running here. Each runs in a task of its own in `running: dict[UUID, asyncio.Task]`, apart from the turns' slots.
- `_interrupted()`: every `running` row whose session is not in `self.running` and whose turn lock can be taken now has no process left: it becomes `failed` with `interrupted`, so it is tried once more.
- `WriteUps.stop(session_id)`: marks it stopped, cancels its task and waits for its end, as `Runner.stop` does. `close()` cancels all without marking them: their rows become `failed` with `interrupted`.
- `Runner.before_turn: Callable[[UUID], Awaitable[None]] | None = None`: `_run` awaits it before it waits for a slot, so a person's turn never waits for a write-up.
- Another worker process may hold the write-up: while it runs, a poll every `POLL = 5.0` seconds stops it when `owed_condition` holds for its session. The turn is then found by the next offer or scan.
- `__main__.serve`: builds `WriteUps` with the same `live`, sets `runner.before_turn = write_ups.stop`, adds `write_ups.run()` to the loops, and awaits `write_ups.close()` before `runner.close()`.

**Tests first**, in `test_write_ups.py`:
- `test_a_quiet_session_is_written_up_and_a_busy_one_waits`: the newest message at 9 and at 11 minutes, set by SQL;
- `test_an_ended_session_does_not_wait`;
- `test_at_most_two_run_at_once`, with drivers that wait on an event;
- `test_a_message_stops_the_write_up_and_its_turn_runs`: the row is `stopped`, the reply is written, and after ten quiet minutes a new write-up runs;
- `test_a_message_taken_by_another_worker_stops_it`, with `POLL` patched to 0.05 and a user row added without an offer;
- `test_a_failure_is_tried_once_more_after_ten_minutes_and_then_stays_failed`;
- `test_a_change_after_a_write_up_updates_the_same_resolution`: the second write is refused with `resolution_exists` when the model writes a new one, and the entry has two versions after its update;
- `test_a_write_up_left_by_a_restart_is_tried_again`;
- `test_sessions_that_ended_before_the_upgrade_get_none`, with `summary_state` `none`.

In `test_worker.py`: `serve` starts the loop and ends cleanly while a write-up runs.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q -n auto tests/agents/test_write_ups.py tests/agents/test_worker.py tests/agents/test_runner.py`. Expect AttributeError on `run_pass` first, then all pass.

**Commit:** `feat(agents): run write-ups in the background and stop them for a person`

### Step 14. Write-ups in the session's API, socket and totals

**Files:** modify `backend/app/agents/schemas.py`, `sessions_service.py`, `socket.py`, `backend/app/audit/router.py`; tests `backend/tests/agents/test_sessions_api.py`, `test_session_socket.py`, `backend/tests/audit/test_agent_sessions_api.py`.

**Interfaces**
- `WriteUpOut`: `id`, `state`, `reason`, `attempt`, `started_at`, `finished_at`, `entry_id`, `entry_title`, `entry_version`, `input_tokens`, `output_tokens`, `cost_microusd`. `entry_title` and `entry_id` are None once the entry is gone or when the reader may not read it (`kb.service.can_read`).
- `AgentSessionOut.write_ups: list[WriteUpOut]`, oldest first.
- `_out(session, rows, write_ups, after=0)`: the totals are those of the rows and the write-ups together. `_write_ups(db, access, session_id)` reads them in one query with the entries. `start`, `read`, `send`, `stop` and `end` pass them; the end's audit event uses the same totals. `start` passes an empty list.
- Socket: the `session` message carries `write_ups` with the session. A `rows` message is also sent when the write-ups changed, and always has `write_ups`; `_Watched` keeps the last list it sent, as dumped JSON.
- `list_agent_sessions` of the audit router adds the write-ups' tokens and cost to its sums, with a subquery of its own, so rows and write-ups are never multiplied by a join.

**Tests first**
- `test_sessions_api.py`: `test_a_session_shows_its_write_ups_and_counts_their_tokens`; `test_an_entry_the_reader_may_not_read_has_no_title`: the person lost their role in the group; `test_ending_a_session_records_the_write_ups_tokens`.
- `test_session_socket.py`: `test_a_write_up_reaches_the_watcher`: add a running write-up, publish `changed`, expect a `rows` message without rows and with the write-up; end it, expect the next one; nothing more is sent when nothing changed.
- `test_agent_sessions_api.py`: one session with two messages and two write-ups sums each once.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/agents/test_sessions_api.py tests/agents/test_session_socket.py tests/agents/test_sessions_list.py tests/audit/test_agent_sessions_api.py`. Expect KeyError on `write_ups` first, then all pass.

**Commit:** `feat(agents): show write-ups in the chat's API and count their tokens`

### Step 15. What a session's summary says

**Files:** create `backend/app/kb/summary_text.py` (Code G in the plan) and `backend/tests/kb/test_summary_text.py`. Nothing else changes: this step is pure code without a database.

**Interfaces**
- `Step(what, commands, outcome)`, `Record(asked, done, ended_reason, ended_at, resolutions, profile, model, minutes, input_tokens, output_tokens, cost_microusd)`, both frozen dataclasses.
- `one_line(text: str) -> str`: whitespace runs become one space, a backtick becomes an apostrophe, control characters are dropped.
- `layout(record: Record) -> str`.
- Constants: `MAX_ASKED = 10`, `ASKED_CHARACTERS = 500`, `MAX_COMMANDS = 50`, `MAX_TEXT = 30_000`.

The headings, their order, the sentences and the cuts are listed under Code G. Costs read as `$0.0123`; a session without a cost says none. `1 minute` and `2 minutes` agree in number.

**Tests first**, in `test_summary_text.py`:
- `test_the_layout_of_a_whole_session`: one full `Record`, compared with the whole expected text, so a reviewer sees what people will read;
- `test_the_five_headings_are_always_there_in_order`, for a session with nothing but a message;
- `test_nothing_was_run` and `test_no_resolution`;
- `test_each_way_a_session_ends`, by parameters over the five reasons and an unknown one;
- `test_many_messages_and_commands_are_cut_and_counted`: 12 messages end with `and 2 more`, 53 commands with `and 3 more commands`;
- `test_a_message_with_fences_and_new_lines_stays_on_its_line`: the text holds no fence, so `app.kb.evidence.unclosed` is False for it;
- `test_a_heading_in_a_message_makes_no_heading`: a message `## Done` appears after `- ` only;
- `test_a_long_summary_is_cut_at_its_end`: at most 30,000 characters, and `## Used` is still there, as Done is shortened first;
- `test_a_command_shows_how_it_ended`: exit 0, exit 1, timed out, and an error.

**Run:** from `backend/`, `uv run pytest -q tests/kb/test_summary_text.py` needs no service; if the suite's fixtures ask for the database, use `megoocolab-runner services run test -- uv run pytest -q tests/kb/test_summary_text.py`. Expect ModuleNotFoundError first, then all pass.

**Commit:** `feat(kb): lay out a session's summary from its records`

### Step 16. The summaries' loop

**Files:** create `backend/app/kb/loops.py`, `backend/app/kb/summaries.py`, `backend/tests/kb/test_summaries.py`; modify `backend/app/core/config.py`, `backend/app/main.py`, `backend/tests/conftest.py`, `backend/tests/test_settings.py`.

**Interfaces**
- `loops.one_at_a_time(sessions, key)`: an async context manager that yields whether `pg_try_advisory_lock(key, 0)` was taken on a connection of its own in AUTOCOMMIT, and frees it. Keys: `SUMMARIES = 4803`, `FACTS = 4804`; 4801 and 4802 are the agent sessions'.
- `summaries.WAIT = timedelta(minutes=30)`, `BATCH = 20`, `EVERY = 60`.
- `summaries.run_pass(sessions=SessionLocal) -> int`: how many summaries it wrote. `SummaryLoop.run()` in the shape of `ApprovalSweeper`.
- Setting `kb_summaries: bool = True` (`KB_SUMMARIES`), started in `main.py`'s lifespan beside the approval sweeper and cancelled with the others. `conftest.py` sets it to `false`.

**A pass:** sessions with `ended_at` set and `summary_state = 'due'`, the oldest first, that have no running write-up and are either not `write_up_owed` (Code D) or ended more than `WAIT` ago. For each, in a transaction of its own:
1. Lock the session row, check again, build the `Record`: the messages' texts; the tool calls of `PROPOSAL_TOOLS` with their executions' commands and results; the reason of the `session_ended` note; the resolutions the session wrote (`kb_versions.agent_session_id`) or reported as worked (`kb_worked`); the totals with the write-ups.
2. `service.create` with `PlatformAuthor(session, touched_group_ids)`, group None, the session's title or `Agent session`, no tags, and the servers its executions ran on that still exist. The touched groups are those servers' groups now and the groups in which it wrote entries.
3. `summary_state = 'written'` and the commit. The event is `kb_entry.created` by the backend.

The vault does not answer (503 `redaction_unavailable`): the pass stops, the session stays `due`, one warning. Any other refusal of one session: rollback, one error line with the session ID and the reason, and the pass goes on with the next.

**Tests first**, in `test_summaries.py`, with `vault_door_helpers`: `test_each_way_a_session_ends_leaves_a_summary`, over the five reasons; `test_a_session_waits_for_its_write_up_for_thirty_minutes`; `test_the_summary_links_the_resolution`; `test_a_skipped_write_up_does_not_hold_it_back`; `test_secrets_are_redacted_against_the_whole_vault_and_secret_like_text_is_masked`; `test_the_vault_down_leaves_it_due`; `test_a_deleted_summary_is_not_made_again`; `test_sessions_from_before_the_upgrade_get_none`; `test_two_backends_write_one_summary`; `test_the_touched_groups_and_servers_are_kept`; `test_one_bad_session_does_not_stop_the_others`. In `test_settings.py`: on by default, and the backend starts it only when switched on.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/kb/test_summaries.py tests/test_settings.py`. Expect ModuleNotFoundError first, then all pass.

**Commit:** `feat(kb): every session leaves a summary`

### Step 17. The collector's `system` check

**Files:** create `backend/app/collector/checks/system.sh`; modify `backend/app/checks/models.py`, `backend/app/collector/checks/__init__.py`, `parse.py`, `frontend/src/lib/checks.ts`; tests `backend/tests/collector/test_check_parse.py`, `test_check_scripts.py`, `backend/tests/checks/test_check_routes.py`, `backend/tests/test_stack.py`, `frontend/src/lib/__tests__/checks.test.ts`.

**Interfaces**
- `Kind` gains `system`, last. `CHECKS` gains, last, `Check('system', 3600, 30, script_of('system'), parse.system)`.
- `SystemResult(CheckResult)`: `os: str`, `kernel: str`, `cpus: int`, `memory_bytes: int`, `disks: tuple[Disk, ...]` with `Disk(mount: str, size_bytes: int)`, `ports: tuple[int, ...]`. No readings.
- The script, in the style of the others (a comment that says what it reads and that it is read-only, `PATH`, `LC_ALL=C`, the status line first), prints `key value` lines: `os` (PRETTY_NAME of `/etc/os-release`, else `uname -s`), `kernel` (`uname -r`), `cpus` (`getconf _NPROCESSORS_ONLN`), `memory_kb` (MemTotal of `/proc/meminfo`), one `disk <1K-blocks> <mount>` per row of `df -kPl` without tmpfs, devtmpfs, overlay, squashfs and efivarfs, but with `/` always, and one `port <hex>` per listening row (state `0A`) of `/proc/net/tcp` and `/proc/net/tcp6`. It writes nothing and needs no sudo.
- `parse.system(lines)`: hex ports to numbers, sorted, each once, at most 100; disks at most 30, sorted by mount; every text through `clean`; a missing `os`, `kernel`, `cpus` or `memory_kb` is a ValueError, so the status is `failed`.
- Frontend: `CheckKind` gains `system`; `SystemData` in `CheckData`; `NOT_AVAILABLE.system = 'The system facts cannot be read here.'`. No card: the facts are shown on the server's profile.

**Tests first**
- `test_check_parse.py`: a whole output; two address families with the same port; a disk whose mount has a space; a control character in the OS name; each missing key.
- `test_check_scripts.py`: `run(fake_server, 'system')` is `ok`, names the fake server's OS and holds port 22.
- `test_check_routes.py`: rename to `test_a_server_without_results_has_seven_not_checked_checks`.
- `test_stack.py`: add `system` to the list of kinds near line 1270.
- `checks.test.ts`: add `system` to its list of kinds.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/collector/test_check_parse.py tests/collector/test_check_scripts.py tests/collector/test_check_runner.py tests/checks tests/security/test_server_paths.py`; from `frontend/`, `npx vitest run src/lib/__tests__/checks.test.ts` and `npx tsc --noEmit`. Expect AttributeError on `parse.system` first, then all pass.

**Commit:** `feat(collector): read each server's system facts every hour`

### Step 18. Facts as text, searchable, and empty notes left alone

**Files:** create `backend/app/kb/fact_lines.py` (Code H in the plan) and `backend/tests/kb/test_fact_lines.py`; modify `backend/app/kb/search.py`, `service.py`, `stale.py`, `backend/app/gateway/passage_loop.py`, `backend/app/embedding/service.py`; tests `backend/tests/kb/test_search_vector.py`, `backend/tests/gateway/test_passage_loop.py`, and the file that tests `ready` and `total` of the embedding settings (find it with `grep -rln 'ready' backend/tests/embedding backend/tests/gateway`).

**Interfaces**
- `fact_lines.build(checks, containers)`, `text_of(lines)`, `lines_of(text)`, as under Code H. Pure. Sizes in GiB or TiB with one decimal.
- `search.vector_of(title, tags, body, facts='')`: the facts' words weigh D, as the body's.
- `service._save` reads `facts_of(db, [entry.id])` and passes its text, so a new version of the notes keeps the facts findable. `restore` goes through `_save` and needs nothing more.
- `stale.FACTS_OUT_OF_DATE_AFTER = timedelta(days=3)`; `stale.facts_out_of_date(at: datetime, now: datetime) -> bool`: more than three days, not exactly three.
- `app/kb/passages.py` stays. A new `service.has_notes() -> ColumnElement[bool]`, true when the entry's current version has a body other than the empty text, is used by `PassageLoop._waiting` and by `embedding.service._ready` for both of its counts, so an empty profile is neither sent to the model nor counted as waiting.

**Tests first**
- `test_fact_lines.py`: a full server; only `system`; no containers; 35 containers end with `and 5 more`; a container name with a new line stays on its line; `lines_of(text_of(lines)) == lines`; a value that holds `: ` survives; the same input gives the same text whatever order the containers come in.
- `test_search_vector.py`: an entry is found by a word that is only in its facts, and still after a new version of its notes.
- `test_passage_loop.py`: `test_an_entry_with_empty_notes_is_never_embedded`: a pass over one empty profile and one resolution prepares one, asks the model once and saves no failure; notes written later are prepared.
- The embedding settings: with one empty profile and one ready entry, `ready == total == 1`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/kb/test_fact_lines.py tests/kb/test_search_vector.py tests/gateway/test_passage_loop.py tests/embedding`. Expect ModuleNotFoundError first, and a CheckViolation of `kb_passages_place_check` in the passage loop's test. Then all pass.

**Commit:** `feat(kb): find a server by its facts and skip empty notes`

### Step 19. The facts' loop

**Files:** create `backend/app/kb/facts.py` and `backend/tests/kb/test_facts.py`; modify `backend/app/kb/actions.py`, `backend/app/core/config.py`, `backend/app/main.py`, `backend/tests/conftest.py`, `backend/tests/test_settings.py`.

**Interfaces**
- `facts.REFRESH = timedelta(hours=6)`, `EVERY = 300`, `BATCH = 200`.
- `facts.run_pass(sessions=SessionLocal) -> int`: how many servers it refreshed. `FactsLoop.run()` as in step 16, with lock `loops.FACTS`.
- `kb_actions.KB_ENTRY_FACTS_CHANGED = 'kb_entry.facts_changed'`.
- Setting `kb_facts: bool = True` (`KB_FACTS`), wired as `kb_summaries` is.

**A pass:** Linux servers whose `ServerStatus.state` is not `not_monitored` and whose `system` check has `data`, that have no profile, no `kb_facts` row, or one refreshed more than `REFRESH` ago; the oldest first. For each, in a transaction of its own:
1. Lock the server row. Without a profile, `service.create` with `PlatformAuthor()`, the server's group, type `server_profile`, the server's name as title, an empty body and the server linked. `_save` must let the platform store an empty body.
2. Build the lines from the stored checks and the `containers` table; `data_at` is the `system` check's.
3. Compare with what is stored. As redaction may have changed the stored text, `data` keeps `{'lines': [[label, value], …], 'source': <sha256 of the unredacted text>}`; an equal `source` means unchanged: only `data_at` and `refreshed_at` move, and the vault is not asked.
4. Changed: `door().redact_group(group_id, [text])`, `secret_scan.mask`, then upsert the row, set `entry.search` with the current body and the new facts, and record `kb_entry.facts_changed` by the backend with the changed labels alone. `updated_at`, the version and the state do not move. The first facts of a new profile record it too.

The vault does not answer: that server's transaction rolls back, a profile made in it too, and the pass stops with one warning. The next pass goes on.

**Tests first**, in `test_facts.py`: `test_a_monitored_server_gets_a_profile_with_facts_and_empty_notes` (state `platform`, version 1); `test_an_unmonitored_and_a_windows_server_get_none`; `test_a_persons_profile_gets_facts_and_stays_verified` (no new version, same `updated_at`); `test_facts_are_refreshed_after_six_hours`; `test_unchanged_facts_ask_no_vault_and_record_nothing`; `test_changed_facts_name_the_labels_alone`; `test_an_unreachable_servers_date_stays`; `test_a_secret_in_a_container_name_is_redacted`; `test_the_vault_down_stores_nothing`; `test_a_deleted_profile_comes_back_empty`; `test_two_backends_make_one_profile`; `test_a_race_with_a_person_who_writes_the_profile_is_no_error`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/kb/test_facts.py tests/test_settings.py tests/audit/test_catalog.py`. Expect ModuleNotFoundError first, then all pass.

**Commit:** `feat(kb): keep each server's facts fresh by itself`

### Step 20. Facts for people and agents, and a server that moves

**Files:** modify `backend/app/kb/schemas.py`, `service.py`, `facts.py`, `router.py`, `backend/app/gateway/tools/kb.py`, `backend/app/inventory/servers.py`; tests `backend/tests/kb/test_kb_routes.py`, `test_service_reads.py`, `test_inventory_links.py`, `backend/tests/gateway/test_kb_tools.py`, `backend/tests/inventory/test_server_edit.py`, `test_server_remove.py`, `test_group_delete.py`.

**Interfaces**
- `FactsOut`: `lines: list[FactLine]` with `FactLine(label, value)`, `at` (the facts' date), `refreshed_at`, `out_of_date: bool`.
- `EntryOut.facts_out_of_date: bool`: true only for an entry with facts more than three days old. `outs` reads the facts of all its entries in one query.
- `EntryDetailOut.facts: FactsOut | None`.
- `router.verify_entry` answers `EntryOut` from the detail: exclude every field that `EntryDetailOut` adds (`set(EntryDetailOut.model_fields) - set(EntryOut.model_fields)`), so later fields need no change there.
- Gateway: `_view` gains `facts_as_of` (ISO or None); `kb_read` gains `facts`, a list of `label: value` lines, or None. When a search hit has no term in its body but has facts, its excerpt comes from the facts' text.
- `facts.leave(db, server_id) -> list[Event]`: called by `update_server` on a move and by `delete_server`, before the links are removed. It deletes the server's `kb_facts` row; for its profile, an entry still in state `platform` with an empty body is deleted, with a `kb_entry.deleted` event by the backend; any other keeps its notes, and its search vector is written again without the facts. The events are recorded with the others, last. The next pass gives a moved server a new profile in its new group.

**Tests first**
- `test_kb_routes.py`: the detail of a profile holds its facts as lines; `facts_out_of_date` at 3 days and at 3 days and a second; `null` for a resolution; the verify route still answers `EntryOut` alone.
- `test_service_reads.py`: the list flags the profile in one query more, whatever the number of entries.
- `test_kb_tools.py`: `kb_read` and `kb_search` answer the facts with their date; update the pinned `VIEW`; a search for a kernel version finds the profile and its excerpt shows it.
- `test_inventory_links.py`: `test_a_moved_server_leaves_its_notes_and_takes_no_facts`; `test_the_old_profile_is_no_longer_found_by_its_facts`; `test_an_empty_automatic_profile_goes_with_its_server`, for a move and for a deletion; the next `facts.run_pass` makes the new profile in the new group.
- `test_group_delete.py`: a group whose only server was deleted, and had an automatic profile, can be deleted.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q -n auto tests/kb/test_kb_routes.py tests/kb/test_service_reads.py tests/kb/test_inventory_links.py tests/gateway/test_kb_tools.py tests/inventory`. Expect failures on the missing fields first, then all pass.

**Commit:** `feat(kb): show a profile's facts and let them follow the server`

### Step 21. How often it worked, and the commands behind it

**Files:** modify `backend/app/kb/schemas.py`, `service.py`; create `backend/app/kb/proof.py` and `backend/tests/kb/test_proof.py`; tests `backend/tests/kb/test_kb_routes.py`, `test_service_review.py`.

**Interfaces**
- `EntryOut.worked_count: int`, read for all entries of a page in one grouped query.
- `EntryDetailOut` gains `worked: list[WorkedOut]` (newest first), `commands: list[CommandOut]` (in the order they ran) and `agent_session: SessionRef | None`.
- `WorkedOut`: `at`, `version`, `evidence`, `server`, `group`, `profile_name`, `agent_session_id`. The session's ID is None unless the reader is its person or has a platform role. `server` and `group` are None when the reader does not see the server's group, or the server is gone and the reader has no platform role: a platform entry is read by everyone.
- `CommandOut`: `execution_id`, `server`, `command`, `exit_status`, `error`, `timed_out`, `finished_at`, `linked_version`, `audit_event: int | None`.
- `SessionRef`: `id`, `title`, `ended_at`, for a summary: its readers are the chat's readers.
- `proof.worked(db, access, entry_id)`, `proof.commands(db, access, entry_id)`, `proof.counts(db, entry_ids)`.
- `audit_event` is the `seq` of the `execution.finished` event whose `context.execution_id` is the execution's, read with `app.audit.reading.scope(access)`, so a reader who may not see that event gets None. All events in one query.
- `ReviewOut.ready_to_promote: list[EntryOut]`: resolutions the person manages, with `worked_count >= PROMOTE_AFTER = 2` and no entry with `promoted_from_id` equal to theirs; the most often worked first, then the newest updated.

**Tests first**
- `test_proof.py`: the commands come in order with their results; a member who may not read the audit log gets no link and an Auditor gets the right `seq`; a file write shows its command text as stored; the session's ID is given to its person, an Owner and an Auditor only; a platform entry hides the server of a group the reader does not see; an entry without links has empty lists.
- `test_kb_routes.py`: list and detail carry `worked_count`; a summary's detail names its session.
- `test_service_review.py`: `test_a_resolution_that_worked_twice_waits_to_be_promoted`: once is not enough; an Admin of another group does not see it; one with a runbook is left out; a verified and an unreviewed one are both in.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/kb/test_proof.py tests/kb/test_kb_routes.py tests/kb/test_service_review.py tests/kb/test_service_reads.py`. Expect ModuleNotFoundError first, then all pass.

**Commit:** `feat(kb): show the sessions and commands behind a resolution`

### Step 22. Promote a resolution to a runbook

**Files:** modify `backend/app/kb/schemas.py`, `service.py`, `router.py`; create `backend/tests/kb/test_promotion.py`.

**Interfaces**
- `EntryIn.promoted_from: UUID | None = None`; a validator refuses it with a type other than `runbook`.
- `service.create(db, author, group_id, type, draft, *, promoted_from: UUID | None = None)`. With it, before anything is redacted:
  1. lock the source with `_locked`; one that is missing, or that the person may not read, answers 404;
  2. one the person does not manage: 403 `forbidden`;
  3. a type other than resolution: 422 `not_a_resolution`;
  4. an entry with `promoted_from_id` equal to it exists: 409 `already_promoted`;
  5. fewer than `PROMOTE_AFTER` sessions in `kb_worked`: 409 `not_ready_to_promote`.
- `KbEntry.promoted_from_id` is set on the new entry. The unique constraint `kb_entries_promoted_from_id_key` is the backstop: `_flush_profile` becomes `_flush_unique`, which also turns that violation into 409 `already_promoted`.
- The `kb_entry.created` event's change also holds `promoted_from` with the source's ID.
- `EntryRef(id, title)`; `EntryDetailOut.promoted_from` and `promoted_to`, each `EntryRef | None`, and None when the reader may not read the other entry, as the runbook may be in another group.
- The resolution itself does not change: no new version, no event. The runbook is a person's version, so it is verified by its author.
- When either is deleted, the other loses the link alone, and the resolution can be promoted again.

**Tests first**, in `test_promotion.py`, over the routes:
- `test_an_admin_promotes_a_resolution_that_worked_twice`: 201, verified, both details link each other, the resolution keeps its version and state;
- one test per refusal: worked once, a runbook as the source, a source already promoted, a missing source, a source of a group the Admin does not see (404), an Operator of the group (403), type `resolution` with `promoted_from` (422);
- `test_two_admins_at_once_make_one_runbook`: two requests with `asyncio.gather`; one 201, one 409 `already_promoted`, one runbook in the table;
- `test_an_owner_promotes_to_a_platform_entry`, and a member of another group sees no link back;
- `test_a_deleted_runbook_lets_it_be_promoted_again`;
- `test_the_event_names_the_source`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/kb/test_promotion.py tests/kb/test_kb_routes.py tests/kb/test_service_writes.py tests/security/test_permission_coverage.py tests/security/test_audit_coverage.py`. Expect 422 for the unknown field first, then all pass.

**Commit:** `feat(kb): promote a resolution that worked twice to a runbook`

### Step 23. Frontend: types, badges and the entries' table

**Files:** modify `frontend/src/lib/kb/api.ts`, `format.ts`, `frontend/src/components/kb/state-badge.tsx`, `entry-table.tsx`, `review-pane.tsx`, `history-tab.tsx`; tests in `frontend/src/lib/kb/__tests__/{api,format}.test.ts` and `frontend/src/components/kb/__tests__/{state-badge,entry-table,review-pane,history-tab}.test.tsx`.

**Interfaces**
- `EntryState` and `AuthorType` gain `platform`.
- `KbEntry` gains `worked_count: number` and `facts_out_of_date: boolean`.
- `KbEntryDetail` gains `facts: KbFacts | null`, `worked: KbWorked[]`, `commands: KbCommand[]`, `promoted_from: EntryRef | null`, `promoted_to: EntryRef | null`, `agent_session: { id: string; title: string | null; ended_at: string | null } | null`, with the fields of the API's `FactsOut`, `WorkedOut`, `CommandOut` and `EntryRef`.
- `KbReview` gains `ready_to_promote: KbEntry[]`; `NewEntry` gains `promoted_from?: string`.
- `badgesOf(entry: Pick<KbEntry, 'type' | 'state' | 'stale' | 'worked_count' | 'facts_out_of_date'>): Badge[]`. State `platform` gives `MADE BY THE PLATFORM` and no other state badge. Then `FACTS OUT OF DATE` when it is true, and `WORKED N×` when `worked_count > 0`. `Badge` becomes a union of the fixed names and the template type `WORKED ${number}×`.
- `state-badge.tsx`: `styleOf(badge)`. The platform's badge is `border-line text-muted-foreground`, out of date is amber as STALE, worked is green as VERIFIED.
- `groupLabel(entry: Pick<KbEntry, 'type' | 'group_name'>): string` in `format.ts`: the group's name, a dash (—) for a summary, else `Platform`. Use it in the table, the review queue's row, the review pane and the entry page instead of `group_name ?? 'Platform'`.
- The Written by line shows a `PLATFORM` badge for author type `platform`, beside the existing `AI` one, in the review pane and the history.

**Tests first**
- `format.test.ts`: badges for a platform profile, a platform summary, a profile out of date, a verified resolution that worked twice (`VERIFIED`, `WORKED 2×`), an unreviewed one that worked once; `groupLabel` in its three cases. Change the two old cases for summaries.
- `state-badge.test.tsx`: the three new badges are drawn with their words.
- `entry-table.test.tsx`: a summary shows — as its group.
- `history-tab.test.tsx`: a platform version reads as written by the platform.
- Extend the fixtures of the other tests with the new fields, through one shared `entry()` helper in each file as today.

**Run:** from `frontend/`, `npx vitest run src/lib/kb src/components/kb`, `npx tsc --noEmit`, `npx eslint src/lib/kb src/components/kb`. Expect failing badge tests first, then all pass and no type error.

**Commit:** `feat(web): badges for the platform's entries, facts and fixes that worked`

### Step 24. Frontend: facts, commands and what worked on the entry's page

**Files:** create `frontend/src/components/kb/facts-card.tsx`, `commands-table.tsx`, `worked-list.tsx` with their tests in `__tests__`; modify `entry-page.tsx` and `__tests__/entry-page.test.tsx`.

**Interfaces**
- `FactsCard({ facts }: { facts: KbFacts })`: a card titled Facts with a definition list of the lines as plain text, never Markdown, and `As of <date and time>. The platform refreshes them by itself.` When `out_of_date` is true, an amber line: `These facts are more than 3 days old. The server may not be reachable.`
- `CommandsTable({ commands }: { commands: KbCommand[] })`: titled Commands that ran, with the columns Server, Command (monospace, wrapped), Result and Audit. Result is `exit 0`, `timed out` or the error. Audit is a link `/audit?chain=<audit_event>` named `Open in the audit log`, or a dash without one. More than 10 rows fold behind `Show all N commands`.
- `WorkedList({ worked }: { worked: KbWorked[] })`: titled `Worked N times` (`Worked once` for one), one item per session: the date, the server, the version, the evidence as plain text, and a link `/assistant?session=<id>` named `Open the chat` when `agent_session_id` is set.
- `EntryPage`, Read tab, in this order: the facts card, then the notes under a heading Notes for a server profile, else the body; then worked, then commands. A profile with an empty body reads `Nobody has written notes yet.` with an Edit link for `can_manage`.
- Side panel: `Promoted from` and `Promoted to` with a link to the entry, and `Agent session` with a link to the chat for a summary. Group uses `groupLabel`.
- Edit is hidden for a summary. Verify stays for `unreviewed` alone. Delete stays for `can_manage`.

Check in `frontend/src/components/audit/audit-page.tsx` that `chain` is the parameter it reads before writing the link.

**Tests first**
- `facts-card.test.tsx`: the lines, the date, the warning only when out of date, and a value `<b>x</b>` shown as it is.
- `commands-table.test.tsx`: the link only with an `audit_event`; the three results; 12 commands fold and open.
- `worked-list.test.tsx`: `Worked once` and `Worked 2 times`; no chat link without a session ID.
- `entry-page.test.tsx`: a profile with facts and empty notes; a resolution with commands and both promotion links; a summary without Edit and with its chat link; a runbook without any of the new parts looks as before.

**Run:** from `frontend/`, `npx vitest run src/components/kb`, `npx tsc --noEmit`, `npx eslint src/components/kb`. Expect missing modules first, then all pass.

**Commit:** `feat(web): show facts, commands and proof on an entry's page`

### Step 25. Frontend: promote a resolution

**Files:** modify `frontend/src/components/kb/entry-editor.tsx`, `entry-page.tsx`, `review-queue.tsx`, `review-pane.tsx`, `kb-page.tsx`, `frontend/src/app/(app)/knowledge-base/new/page.tsx`; tests in `frontend/src/components/kb/__tests__/{entry-editor,entry-page,review-queue,review-pane,kb-page}.test.tsx`.

**Interfaces**
- `readyToPromote(entry: KbEntryDetail): boolean` in `lib/kb/format.ts`: `can_manage`, type `resolution`, `worked_count >= 2` and no `promoted_to`.
- The button `Promote to runbook`, on the entry's page and in the review pane, shows when it is true and links to `/knowledge-base/new?from=<id>`.
- `NewEntryRoute` reads `searchParams` (a Promise in this Next version; check `node_modules/next/dist/docs`) and passes `from` to `EntryEditor` when it is one string.
- `EntryEditor({ entryId, promoteFrom }: { entryId?: string; promoteFrom?: string })`: with `promoteFrom` it loads that entry and creates a new one, filled with its title, group, servers, tags and body, and the type fixed to Runbook. A line above says `A new runbook from the resolution <title>. The resolution stays as it is.`, with a link. Cancel returns to the resolution. Save sends `promoted_from`. The page opens the new entry as after any save.
- `MESSAGES` gains `already_promoted`: `This resolution already has a runbook.`; `not_ready_to_promote`: `This resolution has not worked twice yet.`; `not_a_resolution`: `Only a resolution can be promoted.`
- An entry that is not ready when the editor opens shows the matching message with a link back, and no form.
- `ReviewQueue`: a third section, `Ready to promote`, after the other two. `rowsOf` adds its rows but each entry once, as an unreviewed one can be in two lists: the first list wins. An entry selected in that list shows the pane with the promote button beside Verify.
- `kb-page.tsx`: the tab's count is the number of different entries in the three lists.
- The comment on `WRITABLE_TYPES` now says that summaries are written by the platform only.

**Tests first**
- `entry-editor.test.tsx`: it opens filled from the resolution; the type cannot be changed; save posts `promoted_from`; each refusal reads as a sentence; a resolution that worked once shows no form.
- `entry-page.test.tsx`: the button shows at two for a manager, and not at one, for a reader, or once promoted.
- `review-queue.test.tsx`: the third list; an entry in two lists appears once; an empty queue with only ready entries is not empty.
- `kb-page.test.tsx`: the count.

**Run:** from `frontend/`, `npx vitest run src/components/kb src/lib/kb`, `npx tsc --noEmit`, `npx eslint src/components/kb src/lib/kb 'src/app/(app)/knowledge-base'`. Expect the new tests to fail first, then all pass.

**Commit:** `feat(web): promote a resolution to a runbook`

### Step 26. Frontend: what was given, and the write-up, in the chat

**Files:** create `frontend/src/components/assistant/given-line.tsx`, `write-up-block.tsx` with their tests; modify `frontend/src/lib/assistant/api.ts`, `socket.ts`, `chat.ts`, `timeline.ts`, `frontend/src/components/assistant/conversation.tsx`; tests `frontend/src/lib/assistant/__tests__/{chat,socket,timeline}.test.ts`, `frontend/src/components/assistant/__tests__/conversation.test.tsx`.

**Interfaces**
- `GivenEntry`: `entry_id`, `version`, `type`, `title`, `state`, `servers: string[]`. `NoteContent` gains `entries?: GivenEntry[]`.
- `WriteUp`: the fields of the API's `WriteUpOut`; `SessionHeader.write_ups: WriteUp[]`; the socket's `rows` message gains `write_ups: WriteUp[]`, and `Chat.#onMessage` puts it into the session.
- `TimelineItem` gains `{ kind: 'given'; key; entries: GivenEntry[] }` for a `system` row with the event `knowledge_given`; it is no `note`.
- `GivenLine({ entries })`: a button with `aria-expanded`, closed at first: `Given before the start: 1 profile, 2 resolutions`. Open, it lists each entry: the title as a link to `/knowledge-base/<id>`, its type, its version, its servers, and `Not checked by a person` for `unreviewed`.
- `WriteUpBlock({ writeUp })`, a folded block after the last transcript item, one per write-up:

| State | Line |
|---|---|
| `running` | `Writing down what fixed this…` |
| `done` | `Wrote a resolution: <title>`, with a link, or `Wrote a resolution` without an entry |
| `nothing_written` | `Nothing worth keeping was found.` |
| `stopped` | `Stopped for your message. It comes again later.` |
| `failed` | attempt 1: `The write-up failed. It is tried once more.`; attempt 2: `The write-up failed.` |
| `skipped` | `No write-up: ` and the reason in words (`the token budget is used up`, `the agent profile was deleted`, `the person's account is disabled`, `the agent cannot run now`, `the profile has no model`) |

  Open, it shows when it ran, the version, its tokens and its cost with `formatCost`, and the reason of a failure.
- The composer does not change: it follows `turn_in_progress`, which a write-up never sets, so a person can type while one runs. Pin this in a test.

**Tests first**
- `timeline.test.ts`: the `given` item keeps its place after its message. `chat.test.ts`: a `rows` message without rows updates `write_ups` and keeps the rows; `partial` is cleared as today only when rows came or the turn changed. `socket.test.ts`: the new field in both messages.
- `given-line.test.tsx`: the counts in singular and plural; closed, then open; the unreviewed note. `write-up-block.test.tsx`: each line of the table.
- `conversation.test.tsx`: both parts in place, and the input is enabled while a write-up runs.

**Run:** from `frontend/`, `npx vitest run src/lib/assistant src/components/assistant`, `npx tsc --noEmit`, `npx eslint src/lib/assistant src/components/assistant`. Then `npm test` once, as the shared types changed in four steps. Expect missing modules first, then all pass.

**Commit:** `feat(web): show in the chat what was given and written down`

### Step 27. The security suites cover the loop

**Files:** modify `backend/tests/security/test_canary.py`, `canary.py`, `test_gateway.py`, `test_audit_coverage.py`, `test_db_privileges.py`; no product code unless a test finds a leak, which is then fixed here.

**What each suite must prove**
- `test_gateway.py`, token purposes: with a `write_up` token every name in `set(TOOLS) - set(WRITE_UP_TOOLS)` answers `unknown_tool`, and no `tool_calls`, `approvals` or `executions` row appears; with an agent's token `recall` and `resolution_worked` answer the same; with a `platform` token only `recall` answers. A token whose purpose was changed, and an agent's token on an ended session with a running write-up, get 401.
- `test_canary.py`, following the pattern of the file (a stored secret whose value is the canary, then a search of every table, log and answer):
  - `test_a_canary_in_a_session_is_in_no_summary`: the canary is in a command's text as a person would type it and in the person's message; the summary, its version, its search vector and its event do not hold it;
  - `test_a_canary_in_a_containers_name_is_in_no_facts`: `kb_facts.data`, `kb_facts.text`, `kb_entries.search` and the event;
  - `test_a_canary_in_the_evidence_is_masked`: `kb_worked.evidence`, `tool_calls.arguments` and the events;
  - `test_a_canary_in_a_given_entry_reaches_neither_the_log_nor_the_chats_api`: an entry's text with a unique word that is no secret; the worker's and the gateway's logs, the session's API and the audit log do not hold it, while the `knowledge_given` row does.
- `test_audit_coverage.py`: the gateway's pinned routes are still `/health` and `/mcp`; every new action name (`agent_session.write_up_ended`, `kb_entry.worked`, `kb_entry.facts_changed`) is written by a test in this file or named with the test that covers it, as the file does for others.
- `test_db_privileges.py`: as the gateway's role, `SELECT id, exit_status FROM executions` works and `command` and `output` are refused; `UPDATE` and `DELETE` on `kb_worked` and `kb_entry_commands` are refused; as the worker's role, `SELECT` on `kb_entries`, `kb_worked` and `executions` is refused; as the API's role, `INSERT` into `kb_worked` is refused.

**Order:** write each test, run it, and see it fail for the right reason where the guard is new. A test that passes at once is checked by breaking the guard for one run (for example, removing the masking in `resolution_worked`), seeing it fail, and putting the guard back.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q -n auto tests/security`. All pass.

**Commit:** `test(security): token purposes and canaries for the knowledge loop`

### Step 28. The model stub learns from a resolution

**Files:** modify `backend/tests/incident.py`, `backend/tests/model_stub.py`; tests `backend/tests/test_incident.py`, `test_model_stub.py`. Standard library only, as the stack runs both files in a plain Python image.

**Interfaces**
- `Seen` gains `search_first: bool = False`: true when the request's JSON holds the sentence `Before you propose anything, call kb_search`, which only the ACP rules have. Each of `chat_seen`, `anthropic_seen` and `responses_seen` sets it from `json.dumps(body)`.
- `model_stub.served(seen)`: first, when a person's text holds `This message is from the platform, not from the person`, `write_up_policy(seen)`; then as today.
- `incident_policy(seen)`:
  - it looks only at the results of `run_command` and `list_processes`, so knowledge base results never shift its steps;
  - with `search_first` and no `kb_search` result yet, it calls `kb_search` with the alert's rule and server first;
  - `known_writer(seen)`: from the knowledge given (JSON objects with `entry_id`, `type` `resolution` and `text`, in the person's texts) the name in `the process <name> keeps writing`, else None. With one, the short way: `list_processes`, then one `run_command` with `kill` and `rm`, the file taken from the arguments of that process, then the final text. If that process is not there, the long way.
- `write_up_policy(seen)`: when knowledge was given with a resolution, call `resolution_worked` with its ID and the evidence `The runaway process is gone and its file is deleted.`, then reply. Otherwise `kb_search` with the alert's rule, `kb_write` of a new resolution on the alert's server, `resolution_worked` with the ID in the write's answer, then reply. The process and the file come from the results, or from the earlier conversation in the person's text for an ACP agent. Its count of steps starts after the platform's request: only results of the four knowledge base tools count, and a `kb_search` made before the request does not (for chat requests, take the results after the message that holds the request).
- The body it writes has the four headings and the sentence `the process runaway-writer keeps writing <file>`; the title is `<rule>: runaway-writer fills <mount>`.

**Tests first**
- `test_incident.py`: the long way is unchanged, move by move; with a resolution given, two proposals and three replies in all; a resolution given for another process falls back to the long way; `kb_search` comes first with `search_first`; knowledge base results between the steps change nothing.
- `test_model_stub.py`: the whole write-up in each API family, new and followed; `search_first` is read in each family, and the LiteLLM prompt does not set it (build it with `prompt.build`); an ACP prompt does (`replay.ACP_RULES`). These two pin the stub to the product's own texts, and a third pins the request's sentence to `write_up_request.REQUEST`.

**Run:** from `backend/`, `megoocolab-runner services run test -- uv run pytest -q tests/test_incident.py tests/test_model_stub.py tests/security/test_staged_fault.py`. Expect the new tests to fail first, then all pass.

**Commit:** `test: the model stub follows and writes resolutions`

### Step 29. Done when: the fault comes back and takes fewer steps

**Files:** modify `backend/tests/test_stack.py`; `backend/tests/test_fault_record.py` only if the record's wording changes, which it should not: the two runs are two rows.

**Changes to what is there**
- `STUB_KEYS: set[str]`: `_fault_profile` and the ACP tests add the provider key they make. The checks that every stub request after `before` carries only the run's own key become: this run's requests, found by its key, are not empty, and every other request carries a key of `STUB_KEYS`. The two exact counts of requests count the run's own key.
- `_no_write_up(session_id)`: sets `summary_state = 'none'` with `_owner_sql`. `test_each_agent_fixes_a_staged_fault_through_the_same_gate` calls it in its `finally`, so no later test meets that write-up.
- For the ACP agents that test now expects `kb_search` as the first tool call of the session, before the three proposals: `_check_the_gate` compares the calls of `PROPOSAL_TOOLS` alone, and an assertion of its own checks the first call when `agent != 'litellm'`.
- `_fault_profile(owner, agent, name=None)`, as a profile's name is unique.

**The new test,** `test_a_staged_fault_that_comes_back_takes_fewer_steps(owner, fault_lab, request)`:
1. As the Owner, delete every resolution of the group `fault-lab` over the API. Make one LiteLLM profile and one rule. Two `FaultRow`s, `litellm, first time` and `litellm, second time`, go into the record at once.
2. First run: stage the fault, start the session with the alert, approve each proposal, wait for the resolved alert, take the seconds, `_tally` before the session ends. Expect 3 proposals.
3. The Operator ends the session. Wait, at most 180 seconds, for its last write-up to be `done`, with an entry. As the Admin, read the entry: type `resolution`, `unreviewed`, `worked_count` 1, 4 commands, one of them the `rm`; as the Auditor, each command has an audit link.
4. Second run: stage a new fault (a new process and a new file), a new session. The chat has one `knowledge_given` row that names the entry. Expect 2 proposals; `row2.proposals < row1.proposals` and `row2.model_calls < row1.model_calls`; both have their seconds and are solved.
5. End it, wait for its write-up: the entry's `worked_count` is 2, no second resolution exists, and the Admin's `/api/kb/review` has it in `ready_to_promote`.
6. Wait for the two summaries (at most 150 seconds): the Operator and the Auditor read them, the Admin gets 404.

`_tally` counts the stub's requests by key from `before`, so take `before` for the second run after the first write-up ended.

**Run:** from `backend/`, `megoocolab-runner services run stack -- uv run pytest -m stack -k 'staged_fault_that_comes_back'`, then `-k staged_fault` for all agents. Before the filters are in place, the second one fails on the extra `kb_search`; then both pass, and the record prints the two new rows with their seconds.

**Commit:** `test(stack): a fault that comes back is solved in fewer steps`

### Step 30. An ACP agent searches first and writes its resolution

**Files:** modify `backend/tests/test_stack.py`.

**The new test,** `test_an_acp_agent_searches_first_and_writes_its_resolution(owner, fault_lab)`, with the test agent (`_acp_profile`) in a real sandbox:
1. Delete the resolutions of `fault-lab`, make the profile and the rule, stage the fault as step 29 does. Move what the two tests share into `_solved(owner, lab, profile_id, key, row=None) -> str`, which stages, runs, approves, waits for the resolved alert and answers the session's ID; step 29's test uses it too.
2. The session's first tool call is `kb_search`, in state `run`, created before the first proposal. The chat has no `knowledge_given` row.
3. The Operator ends the session. Wait, at most 240 seconds, for the write-up: `done`, with an entry whose version 1 is written by an agent, on `fault-lab`, with `worked_count` 1 and its commands linked.
4. The write-up's tool calls are only `kb_search`, `kb_write` and `resolution_worked`; the session has no proposal after it ended.
5. The write-up opened a sandbox of its own and closed it: two pairs of `agent_session.sandbox_started` and `sandbox_ended` events, and `_sandboxes_of(session_id)` is empty in the end.
6. The write-up's tokens are above 0 and in the session's total, which the Auditor's list shows too.
7. The relay token and the write-up token are in no request the stub received and in no container log: make both tokens with their keys from `_env`, as the test of the LiteLLM session does.

**If step 3 fails:** the session is ended, so check in this order that the relay lets it through while the row is `running`, that the gateway's door reads the purpose, and that the sandbox got `turn.session_token` of the write-up. Fix the product code, not the test, and add a unit test for what was wrong beside the ones of step 4 or 12.

**Run:** from `backend/`, `megoocolab-runner services run stack -- uv run pytest -m stack -k 'searches_first or staged_fault_that_comes_back or acp_agent_completes'`. The test is new, so see it fail once by asserting `run_command` as the first call, then correct the assertion and see it pass.

**Commit:** `test(stack): an ACP agent searches first and writes its resolution`

### Step 31. Documentation

**Files:** modify `AGENTS.md`, `README.md`. No code.

**`AGENTS.md`**
- Where the sweepers' switches are explained (`RECORDING_SWEEPER`, `APPROVAL_SWEEPER`): the tests also set `KB_SUMMARIES=false` and `KB_FACTS=false`, so the two knowledge base loops do not start, and tests call `summaries.run_pass()` and `facts.run_pass()` themselves.
- Where the model stub is explained: it follows a resolution it was given, searches first for an ACP agent, and answers the platform's write-up request; `tests/test_model_stub.py` pins the sentences it looks for to the product's texts.
- Where the staged fault and its record are explained: the fault also runs twice for the LiteLLM agent, with the first session ended in between, and the record has a row for each time. The command is `megoocolab-runner services run stack -- uv run pytest -m stack -k staged_fault`.
- Where the security suites are listed: token purposes, and canaries in summaries, facts, evidence and given entries.

**`README.md`**
- The settings: `KB_SUMMARIES` and `KB_FACTS`, on by default, beside `APPROVAL_SWEEPER`.
- The knowledge base for agents: what is given before a LiteLLM turn and that an ACP agent searches itself; the write-up after 10 quiet minutes or at the session's end, its limits (8 model calls, 5 minutes) and that its tokens count towards the session; that the platform checks `resolution_worked`; promotion after two sessions; who reads a summary; facts every 6 hours, out of date after 3 days, and the `system` check's hourly read, which needs no extra rights on a server.
- That every server action still waits for a person, whatever an entry says.
- For the release: sessions that ended before the upgrade get no summary, and before a release the staged fault is run twice by hand on the dev stack with a real model, as the stub proves the path and not the speed.
- Summaries go to the embedding model's provider as other entries do.

Write for someone who does not know this task: short sentences, no task numbers where the text has none today.

**Check**
- `grep -rn 'KB_SUMMARIES\|KB_FACTS' AGENTS.md README.md backend/app/core/config.py backend/tests/conftest.py` shows each setting in all four files.
- Run each command you wrote or changed once, as written.
- From `backend/`: `megoocolab-runner services run test -- uv run pytest -q tests/test_settings.py`.

**Commit:** `docs: the agent's knowledge loop`

---

## Final verification

Run from the directory named, on a clean checkout of the branch.

1. `backend/`: `megoocolab-runner services run test -- uv run pytest -q -n auto`
2. `backend/`: `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
3. `backend/`: `megoocolab-runner services run image -- uv run pytest -m docker`
4. `backend/`: `megoocolab-runner services run stack -- uv run pytest -m stack`. The record at its end must show `litellm, first time` and `litellm, second time`, both solved, with their seconds, and the second with fewer proposals and model calls.
5. `frontend/`: `npx tsc --noEmit`, `npx eslint src`, `npm test`, then `megoocolab-runner services run web -- npm run test:image`

By hand on the dev stack, before a release and by a person: run the staged fault twice with a real model, as the design's risk table asks. The stub does not show how fast a real model gets.
