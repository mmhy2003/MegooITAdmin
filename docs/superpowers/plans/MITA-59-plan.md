# MITA-59 plan: hybrid knowledge base search and the kb_* gateway tools

**Goal.** An agent finds the right knowledge base entry by an exact error code or by meaning, reads it and writes entries through the gateway without approval, while people search entry bodies on the Knowledge base page and an Owner sets up the embedding model.

**Architecture.** `app/kb/` gains pure text units (`terms.py`, `passages.py`) and one search module (`search.py`) that calls no model. `app/embedding/` holds the Owner's settings and the only caller of the embedding model, shaped like `app/decision/`. The gateway keeps passages up to date in a background loop started by its process, and offers `kb_search`, `kb_read` and `kb_write` as platform-read tools.

## Notes for the reviewer

1. **Refused entries wait longer than one pass.** The design says a refused entry is skipped until the next pass. Passes come every 5 seconds, so a refused text would go to a paid provider about 17,000 times a day, and three old refused entries would block all others for ever. Here a refused entry has its own wait in the loop's memory: 30 seconds, doubling to 5 minutes, cleared by a new version or a settings change. Three refusals in a row still stop the pass.
2. **Page copy.** I could not open the mockup's HTML from this session. The copy in steps 14 and 15 is written from the design and the thread. Compare it with mockup v1 in review; where they differ, the mockup wins.
3. **Unverified library details.** Context7 refused my calls, so the arguments of LiteLLM's `aembedding()` and the pgvector expressions come from memory. Steps 4 and 7 prove them against a stub and against PostgreSQL before anything depends on them.
4. **One existing test changes its order.** With results ordered by keyword score, `test_the_list_filters` with `q="NGINX"` lists the title match before the tag match (step 6).
5. **A known limit.** PostgreSQL keeps word positions in a `tsvector` only up to 16,383. In a body with more words than that, a phrase such as "ora 12541" near the end may be missed. Single words are still found. `search.py`'s docstring says so.

## Conventions for every step

- Backend commands run from `backend/`, frontend commands from `frontend/`. No `-n` for a few files.
- `RUN` below stands for `megoocolab-runner services run test -- uv run pytest -q`.
- Lines are at most 120 columns. Docstrings say what a unit is for, in the style of the files beside it.
- Each step is one commit. Its message ends with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- Never touch a `megooitadmin` Compose project, never read `.env`, never commit `.megoocolab/`, and run containers only through `megoocolab-runner services run`.

## File map

**Created, backend**

| File | Purpose |
|---|---|
| `app/kb/terms.py` | Pure: words, terms of a query, code terms, excerpts |
| `app/kb/passages.py` | Pure: splits a body into passages |
| `app/kb/stale.py` | The 180-day rule, shared by `service.py` and `search.py` |
| `app/kb/search.py` | The search vector, keyword search, meaning search, the merge, the ranking constants |
| `app/embedding/__init__.py`, `models.py`, `actions.py`, `schemas.py`, `client.py`, `service.py`, `router.py` | The embedding model's settings, routes, Test and client |
| `app/gateway/embedding.py` | The embedding model as the settings say now |
| `app/gateway/passage_loop.py` | The loop that keeps passages ready |
| `app/gateway/tools/kb.py` | The three tools |
| `migrations/versions/0040_kb_search.py` | Tables, column, grants, opening kind |
| `tests/embedding_stub.py` | The stub provider |
| `tests/kb/test_terms.py`, `test_passages.py`, `test_search_vector.py`, `test_keyword_search.py`, `test_hybrid_search.py` | |
| `tests/embedding/test_embedding_client.py`, `test_embedding_model_api.py` | |
| `tests/gateway/test_gateway_embedding.py`, `test_passage_loop.py`, `test_dispatch_recorded.py`, `test_kb_tools.py`, `test_kb_write.py`, `tests/kb_tools_helpers.py` | |

**Created, frontend**: `src/lib/embedding-model.ts`, `src/components/settings/embedding-model-page.tsx`, `embedding-model-dialog.tsx`, their two tests, `src/app/(app)/settings/embedding-model/page.tsx`, `src/components/kb/excerpt.tsx` and its test.

**Changed, backend**: `app/kb/{models,service,schemas}.py`, `app/models.py`, `app/main.py`, `app/audit/catalog.py`, `app/vault/{crypto,models,sealing,door}.py`, `app/executor/{openings,vault_door}.py`, `app/core/litellm_quiet.py`, `app/agents/{model_client,acp_names}.py`, `app/gateway/{dispatch,main,__main__}.py`, `app/gateway/tools/__init__.py`, `tests/conftest.py`, `tests/decision_stub.py`, `tests/model_stub.py` and the tests each step names.

**Changed, elsewhere**: `frontend/src/components/settings/settings-tabs.tsx`, `frontend/src/lib/auth/messages.ts`, `frontend/src/components/kb/{kb-page,entry-table,entry-filters}.tsx`, `frontend/src/lib/kb/api.ts`, `tools/fake-server/docker-compose.stack.yml`, `README.md`, `AGENTS.md`.

---

## 1. Passages, terms and excerpts as pure units

**Files:** `app/kb/terms.py`, `app/kb/passages.py`, `tests/kb/test_terms.py`, `tests/kb/test_passages.py`.

**Tests first.** `tests/kb/test_terms.py`:

```python
from app.kb.terms import EXCERPT, MAX_TERMS, excerpt, searchable, terms_of


def text_of(pieces):
    return "".join(piece.text for piece in pieces)


def marked(pieces):
    return [piece.text for piece in pieces if piece.match]


def test_punctuation_is_a_break():
    assert searchable("See /var/log/nginx/error.log, ORA-12541_x!") == "see var log nginx error log ora 12541 x"


def test_a_query_is_split_at_spaces_and_each_term_is_a_phrase():
    assert [(t.text, t.code) for t in terms_of("ORA-12541 listener ENOSPC Nginx")] == [
        ("ora 12541", True), ("listener", False), ("enospc", True), ("nginx", False),
    ]


def test_a_term_counts_once_and_only_punctuation_gives_none():
    assert [t.text for t in terms_of("disk Disk -- disk!")] == ["disk"]
    assert terms_of("-- ?! ...") == []


def test_at_most_32_terms():
    assert len(terms_of(" ".join(f"w{n}" for n in range(50)))) == MAX_TERMS == 32


def test_words_of_other_scripts_are_kept():
    assert searchable("Диск заполнен 磁盘已满") == "диск заполнен 磁盘已满"


def test_an_excerpt_marks_each_match_near_the_most_terms():
    body = "disk " + "filler " * 100 + "The listener failed with ORA-12541 on the disk. " + "tail " * 100
    pieces = excerpt(body, terms_of("ora-12541 disk"))
    assert marked(pieces) == ["ORA-12541", "disk"]
    assert text_of(pieces).startswith("…") and text_of(pieces).endswith("…")
    assert len(text_of(pieces)) <= EXCERPT + 2


def test_a_phrase_over_a_line_break_is_marked_on_one_line():
    assert marked(excerpt("saw ORA\n12541 today", terms_of("ORA-12541"))) == ["ORA 12541"]


def test_without_a_match_the_excerpt_starts_at_start():
    body = "First part.\n\nSecond part."
    assert text_of(excerpt(body, terms_of("absent"), body.index("Second"))) == "…Second part."
    assert text_of(excerpt("Short.", [])) == "Short."
```

`tests/kb/test_passages.py` checks, with `split` and `PASSAGE` imported:

- `[body[s:e] for s, e in split(body)]` for three paragraphs of 500 characters gives two passages, the first holding two paragraphs.
- `"# Cause\n" + "a " * 150 + "\n# Fix\n" + "b " * 150` gives two passages, the second starting with `# Fix`.
- Two short sections (`"# A\nx\n# B\ny"`) stay in one passage.
- One paragraph of 40 lines of 100 characters is cut only at line ends, each passage at most `PASSAGE` long.
- One line of 5,000 letters without a space gives five passages of at most `PASSAGE`, which joined are the line.
- `"磁盘" * 1500` splits into passages of at most `PASSAGE`, and joined they are the body.
- `split("   \n")` is `[(0, 4)]`, and `split("Text.")` is `[(0, 5)]`.
- For each body above, passages are in order, do not overlap, and every character left out is whitespace.

Run `RUN tests/kb/test_terms.py tests/kb/test_passages.py`; it fails with `ModuleNotFoundError: No module named 'app.kb.terms'`.

**Implementation.** `app/kb/terms.py`:

```python
"""The words of the knowledge base's search, in entries and queries alike: a run of letters and digits is a word, and
anything else is a break. Pure."""

import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

MAX_TERMS = 32
CODE_CAPITALS = 4  # a term with a digit, or this many capitals (ENOSPC), is a code term
EXCERPT = 240  # characters of an excerpt, without its "…"
LEAD = 60  # characters of it before the first match

_WORD = re.compile(r"[^\W_]+")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Term:
    """One part of a query between spaces. Its words must follow each other in an entry: ORA-12541 is "ora 12541"."""

    words: tuple[str, ...]
    code: bool

    @property
    def text(self) -> str:
        return " ".join(self.words)


@dataclass(frozen=True)
class Piece:
    text: str
    match: bool


def words(text: str) -> list[str]:
    return [word.lower() for word in _WORD.findall(text)]


def searchable(text: str) -> str:
    """The text as the search vector takes it: its words with one space between them."""
    return " ".join(words(text))


def terms_of(query: str) -> list[Term]:
    """The query's terms, each once, in order. A query of punctuation alone has none."""
    found: dict[tuple[str, ...], Term] = {}
    for part in query.split():
        parts = tuple(words(part))
        if parts:
            code = any(c.isdigit() for c in part) or sum(c.isupper() for c in part) >= CODE_CAPITALS
            found.setdefault(parts, Term(parts, code))
    return list(found.values())[:MAX_TERMS]


def _matches(body: str, terms: Sequence[Term]) -> list[tuple[int, int, int]]:
    """Each place a term is found, in order: its start, its end and the term's number."""
    tokens = [(m.group().lower(), m.start(), m.end()) for m in _WORD.finditer(body)]
    starting = defaultdict(list)
    for number, term in enumerate(terms):
        starting[term.words[0]].append((number, term.words))
    found = []
    for at, (word, start, _) in enumerate(tokens):
        for number, wanted in starting.get(word, ()):
            here = tokens[at : at + len(wanted)]
            if tuple(token[0] for token in here) == wanted:
                found.append((start, here[-1][2], number))
    return found


def _best(matches: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    """The first match with the most different terms close after it."""
    best, most = matches[0], 0
    for at, match in enumerate(matches):
        near = set()
        for _, end, number in matches[at:]:
            if end > match[0] + EXCERPT - LEAD:
                break
            near.add(number)
        if len(near) > most:
            best, most = match, len(near)
    return best


def excerpt(body: str, terms: Sequence[Term], start: int = 0) -> list[Piece]:
    """About EXCERPT characters of the body on one line, around the place with the most terms, each match a piece of
    its own. Without a match it is the text from `start`."""
    matches = _matches(body, terms)
    keep = start
    if matches:
        first = _best(matches)
        keep = first[1]
        start = max(0, first[0] - LEAD)
        if start > 0 and (space := _SPACE.search(body, start, first[0])):
            start = space.end()
    end = min(len(body), start + EXCERPT)
    if end < len(body):
        cut = max(body.rfind(" ", start, end), body.rfind("\n", start, end))
        if cut > max(keep, start):
            end = cut
    pieces, at = [], start
    for left, right, _ in matches:
        if left >= at and right <= end:
            pieces += [Piece(body[at:left], False), Piece(body[left:right], True)]
            at = right
    pieces.append(Piece(body[at:end], False))
    if start > 0:
        pieces.insert(0, Piece("…", False))
    if body[end:].strip():
        pieces.append(Piece("…", False))
    flat = [Piece(_SPACE.sub(" ", piece.text), piece.match) for piece in pieces]
    return [piece for piece in flat if piece.text]
```

`app/kb/passages.py`:

```python
"""Splits an entry's body into passages, the pieces that each get an embedding: at headings and blank lines, then at
line ends, then at spaces. A passage is a start and an end in the body, so no text is copied. Pure."""

import re
from collections.abc import Iterator

PASSAGE = 1200  # the most characters of one passage
SHORT = 200  # a heading starts a new passage only once the one before it is this long
_HEADING = re.compile(r"#{1,6}\s")


def split(body: str) -> list[tuple[int, int]]:
    """The body's passages in order, at least one."""
    spans: list[tuple[int, int]] = []
    start = end = 0  # the passage being filled
    for block_start, block_end, heading in _blocks(body):
        too_long = block_end - start > PASSAGE
        if end > start and (too_long or (heading and end - start >= SHORT)):
            spans.append((start, end))
            start = block_start
        while block_end - start > PASSAGE:
            cut = _cut(body, start)
            spans.append((start, cut))
            start = cut
        end = block_end
    spans.append((start, end))
    return [trimmed for span in spans if (trimmed := _trim(body, *span))] or [(0, len(body))]


def _blocks(body: str) -> Iterator[tuple[int, int, bool]]:
    """The body's blocks: one starts at a heading and after a blank line. Each says whether it starts with a heading."""
    start = at = 0
    heading = blank = False
    for line in body.splitlines(keepends=True):
        is_heading = _HEADING.match(line) is not None
        if at > start and (blank or is_heading):
            yield start, at, heading
            start = at
        if at == start:
            heading = is_heading
        blank = not line.strip()
        at += len(line)
    if at > start:
        yield start, at, heading


def _cut(body: str, start: int) -> int:
    window = body[start : start + PASSAGE]
    return start + ((window.rfind("\n") + 1) or (window.rfind(" ") + 1) or PASSAGE)


def _trim(body: str, start: int, end: int) -> tuple[int, int] | None:
    text = body[start:end]
    if not text.strip():
        return None
    return start + len(text) - len(text.lstrip()), end - (len(text) - len(text.rstrip()))
```

Re-run: all pass. Commit `feat(kb): split bodies into passages and queries into terms`.

---

## 2. Migration 0040: the search vector, passages and the embedding model's row

**Files:** `migrations/versions/0040_kb_search.py`, `app/embedding/__init__.py` (a docstring only), `app/embedding/models.py`, `app/kb/search.py` (the vector alone), `app/kb/models.py`, `app/kb/service.py`, `app/vault/models.py`, `app/models.py`, `tests/conftest.py`, `tests/test_migrations.py`, `tests/security/test_db_privileges.py`, `tests/security/test_gateway.py`, `tests/kb/test_search_vector.py`, `tests/kb/test_service_writes.py`.

**Tests first.**

- `tests/test_migrations.py`: in the 0039 test, remove the assertion on `kb_entries.embedding`, which is gone at head. Add `test_0040_goes_down_and_up_and_fills_the_search_of_existing_entries`:

```python
def test_0040_goes_down_and_up_and_fills_the_search_of_existing_entries():
    def columns() -> set[tuple[str, str]]:
        return {
            tuple(row)
            for row in _fetch(
                "SELECT column_name, udt_name FROM information_schema.columns WHERE table_name = 'kb_entries'"
                " AND column_name IN ('embedding', 'search')"
            )
        }

    tables = "SELECT to_regclass('kb_passages') IS NOT NULL, to_regclass('embedding_model') IS NOT NULL"
    opening = "INSERT INTO vault_openings (id, kind, caller) VALUES (gen_random_uuid(), 'embedding-key', 'gateway')"
    entry = "00000000-0000-0000-0000-000000000040"
    _execute(opening)
    command.downgrade(_config(), "0039")
    try:
        assert columns() == {("embedding", "vector")}
        assert _fetch(tables) == [(False, False)]
        assert _fetch("SELECT count(*) FROM vault_openings WHERE kind = 'embedding-key'") == [(0,)]
        _execute(
            "INSERT INTO kb_entries (id, type, title, tags, current_version, state)"
            f" VALUES ('{entry}', 'runbook', 'Listener down', '{{oracle}}', 1, 'verified')"
        )
        _execute(
            "INSERT INTO kb_versions (entry_id, number, title, body, tags, servers, author_type, author_name)"
            f" VALUES ('{entry}', 1, 'Listener down', 'It says ORA-12541.', '{{oracle}}', '[]', 'human', 'Ada')"
        )
    finally:
        upgrade_to_head()
    try:
        assert columns() == {("search", "tsvector")}
        assert _fetch(tables) == [(True, True)]
        for phrase in ("ora 12541", "oracle", "listener down"):
            found = _fetch(f"SELECT search @@ phraseto_tsquery('simple', '{phrase}') FROM kb_entries WHERE id = '{entry}'")
            assert found == [(True,)], phrase
        assert _fetch("SELECT enabled, model, generation FROM embedding_model") == [(False, None, 1)]
    finally:
        _execute(f"DELETE FROM kb_entries WHERE id = '{entry}'")
```

- `tests/kb/test_search_vector.py` uses the `world`-style fixture of `test_service_writes.py` (`vault_door`, one group, an Admin). It saves an entry titled `Listener down`, tag `oracle`, body `See /var/log/nginx/error.log: ORA-12541. Диск полон.`, and reads as the owner that `search` matches `ora 12541`, `nginx`, `oracle`, `диск полон` and not `12541 ora`; that `ts_filter(search, '{a}')` matches `listener` and not `nginx`; that a change replaces the words of the old body; and that an agent's masked token is not in `search::text`.
- `tests/kb/test_service_writes.py`: remove `assert stored.embedding is None` and `test_a_new_version_clears_the_embedding`. Remove any `.embedding` in `test_service_review.py`.
- `tests/security/test_db_privileges.py`: `API_GRANTS` gets `"embedding_model": {"SELECT", "UPDATE"}` and `"kb_passages": {"SELECT"}`; `EXECUTOR_COLUMN_GRANTS` gets `("embedding_model", c, "SELECT")` for `id`, `api_key`; `GATEWAY_GRANTS` gets `kb_entries` SELECT, INSERT, UPDATE, `kb_versions` SELECT, INSERT, `kb_entry_servers` and `kb_passages` SELECT, INSERT, DELETE; `GATEWAY_COLUMN_GRANTS` gets SELECT on `id, enabled, model, api_base, key_changed_at, updated_at, generation, last_failure, last_failure_at, retry_at` and UPDATE on `last_failure, last_failure_at, retry_at`. Copy `test_the_gateway_reads_the_decision_models_settings_and_not_its_key` for `embedding_model`.
- `tests/security/test_gateway.py`: add to the refused statements `SELECT api_key FROM embedding_model` (`embedding-key`), `UPDATE embedding_model SET model = 'x'` (`embedding-model`), `DELETE FROM kb_entries` (`delete-entry`), `UPDATE kb_versions SET verified_at = now()` (`verify-version`).

Run `RUN tests/test_migrations.py tests/kb tests/security/test_db_privileges.py tests/security/test_gateway.py`; the new tests fail: revision 0040 and the tables do not exist.

**Implementation.** The migration, with the constants and `_in` / `_kind_check` helpers of `0039_knowledge_base.py` (`OLD_KINDS` is its `OLD_KINDS` plus `NEW_KINDS`):

```python
WORD = re.compile(r"[^\W_]+")
SETTINGS = "id, enabled, model, api_base, key_changed_at, updated_at, generation, last_failure, last_failure_at, retry_at"
STATE = "last_failure, last_failure_at, retry_at"


def _words(text: str) -> str:
    """As app.kb.terms.searchable at this revision."""
    return " ".join(word.lower() for word in WORD.findall(text))


def _fill() -> None:
    connection = op.get_bind()
    rows = connection.execute(
        sa.text(
            "SELECT e.id, v.title, v.tags, v.body FROM kb_entries e"
            " JOIN kb_versions v ON v.entry_id = e.id AND v.number = e.current_version"
        )
    ).all()
    update = sa.text(
        "UPDATE kb_entries SET search ="
        " setweight(to_tsvector(CAST('simple' AS regconfig), CAST(:title AS text)), 'A')"
        " || setweight(to_tsvector(CAST('simple' AS regconfig), CAST(:tags AS text)), 'B')"
        " || setweight(to_tsvector(CAST('simple' AS regconfig), CAST(:body AS text)), 'D') WHERE id = :id"
    )
    for row in rows:
        values = {"title": _words(row.title), "tags": _words(" ".join(row.tags)), "body": _words(row.body)}
        connection.execute(update, {"id": row.id, **values})


def upgrade() -> None:
    op.create_table(
        "embedding_model",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("api_base", sa.Text(), nullable=True),
        sa.Column("api_key", sa.LargeBinary(), nullable=True),
        sa.Column("key_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("generation", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("last_failure", sa.Text(), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name="embedding_model_id_check"),
        sa.CheckConstraint(
            "model IS NULL OR char_length(model) BETWEEN 1 AND 200", name="embedding_model_model_check"
        ),
        sa.CheckConstraint("NOT enabled OR model IS NOT NULL", name="embedding_model_ready_check"),
        sa.PrimaryKeyConstraint("id", name="embedding_model_pkey"),
    )
    op.execute("INSERT INTO embedding_model (id) VALUES (1)")
    op.create_table(
        "kb_passages",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("start_at", sa.Integer(), nullable=False),
        sa.Column("end_at", sa.Integer(), nullable=False),
        sa.Column("embedding", VECTOR(), nullable=False),
        sa.CheckConstraint("start_at >= 0 AND end_at > start_at", name="kb_passages_place_check"),
        sa.ForeignKeyConstraint(
            ["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_passages_entry_id_fkey"
        ),
        sa.PrimaryKeyConstraint("entry_id", "number", name="kb_passages_pkey"),
    )
    op.drop_column("kb_entries", "embedding")
    op.add_column(
        "kb_entries",
        sa.Column("search", postgresql.TSVECTOR(), server_default=sa.text("''::tsvector"), nullable=False),
    )
    _fill()
    op.create_index("kb_entries_search_idx", "kb_entries", ["search"], postgresql_using="gin")

    op.execute(f"GRANT SELECT, UPDATE ON embedding_model TO {API}")
    op.execute(f"GRANT SELECT ON kb_passages TO {API}")
    op.execute(f"GRANT SELECT (id, api_key) ON embedding_model TO {EXECUTOR}")
    op.execute(f"GRANT SELECT ({SETTINGS}) ON embedding_model TO {GATEWAY}")
    op.execute(f"GRANT UPDATE ({STATE}) ON embedding_model TO {GATEWAY}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON kb_entries TO {GATEWAY}")
    op.execute(f"GRANT SELECT, INSERT ON kb_versions TO {GATEWAY}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON kb_entry_servers, kb_passages TO {GATEWAY}")
    _kind_check((*OLD_KINDS, "embedding-key"))
```

`downgrade()` deletes the `embedding-key` openings, restores the old check, revokes every grant above, drops the index and `search`, adds `embedding VECTOR()` back (nullable), and drops `kb_passages` and `embedding_model`. The empty default for `search` keeps the stack check's plain SQL inserts working.

- `app/embedding/models.py`: `EmbeddingModelSettings`, copied from `DecisionModelSettings` with the five new columns and the constraint names above.
- `app/kb/models.py`: remove `embedding` from `KbEntry` and its docstring; add `search: Mapped[Any] = mapped_column(TSVECTOR, server_default=text("''::tsvector"), deferred=True)`, the GIN index in `__table_args__`, and:

```python
class KbPassage(Base):
    """A piece of an entry's version, with its embedding: a start and an end in the version's body. Passages of
    another version than the current one, or of another generation of the embedding model, are not used."""

    __tablename__ = "kb_passages"
    __table_args__ = (
        PrimaryKeyConstraint("entry_id", "number", name="kb_passages_pkey"),
        ForeignKeyConstraint(["entry_id"], ["kb_entries.id"], ondelete="CASCADE", name="kb_passages_entry_id_fkey"),
        CheckConstraint("start_at >= 0 AND end_at > start_at", name="kb_passages_place_check"),
    )

    entry_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    number: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer)
    generation: Mapped[int] = mapped_column(Integer)
    start_at: Mapped[int] = mapped_column(Integer)
    end_at: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[Any] = mapped_column(VECTOR())
```

- `app/kb/search.py` for now:

```python
SIMPLE = cast(literal_column("'simple'"), REGCONFIG)


def _weighed(value: str, weight: str) -> ColumnElement:
    vector = func.to_tsvector(SIMPLE, cast(searchable(value), Text))
    return func.setweight(vector, literal_column(f"'{weight}'"), type_=TSVECTOR())


def vector_of(title: str, tags: Sequence[str], body: str) -> ColumnElement:
    """An entry's search vector: its title's words weigh A, its tags' B and its body's D. Without language rules, as
    entries may be in any language. PostgreSQL keeps positions up to 16,383, so a phrase after that many words may be
    missed; its single words are not."""
    concat = _weighed(title, "A").op("||", return_type=TSVECTOR())(_weighed(" ".join(tags), "B"))
    return concat.op("||", return_type=TSVECTOR())(_weighed(body, "D"))
```

- `app/kb/service.py` `_save`: replace `entry.embedding = None` by `entry.search = search.vector_of(cleaned.title, cleaned.tags, cleaned.body)`.
- `app/vault/models.py`: `"embedding-key"` in `OPENING_KINDS`. `app/models.py`: `import app.embedding.models  # noqa: F401`.
- `tests/conftest.py`: `clean_embedding_model`, like `clean_decision_model`, resets every column (`generation = 1`, the state columns NULL).

Re-run, then `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`. Commit `feat(kb): store search vectors, passages and the embedding model's settings`.

---

## 3. The vault opens the embedding key and redacts for the gateway

**Files:** `app/vault/crypto.py`, `app/vault/sealing.py`, `app/vault/door.py`, `app/executor/openings.py`, `app/executor/vault_door.py`, `tests/executor/test_vault_door.py`, `tests/vault/test_vault_door_client.py`, `tests/security/test_vault_storage.py`, `tests/security/test_audit_coverage.py`.

**Tests first.**

- `test_vault_door.py`: `test_the_allow_list` expects `embedding-key` in `KINDS` and `"gateway": {"model-key", "embedding-key", "group-redaction"}`. `OPENINGS` gets `"embedding-key": ("/internal/openings/embedding-key", None, "key")`. `vault_rows` takes `clean_embedding_model`, seals `b"embedding-canary-" + os.urandom(8).hex().encode()` with purpose `embedding-key` bound to `sealing.EMBEDDING_MODEL_ROW` into `embedding_model.api_key`, and answers it with target `None`. Parametrize `test_the_gateway_opens_the_model_key` over `model-key` and `embedding-key`, renamed `test_the_gateway_opens_its_models_keys`. Add `embedding-key` to the kinds refused to the agent, to `RELAY_REFUSED`, and `("embedding-key", "UPDATE embedding_model SET api_key = NULL")` with ID `null-embedding-key` to the not-found cases.
- Same file: `test_only_the_backend_may_ask_a_group_or_vault_redaction` keeps `vault-redaction` for all five callers and `group-redaction` for all but the gateway: parametrize over the nine `(caller, kind)` pairs. Add `test_the_gateway_redacts_for_a_group`, which posts `SCOPE_TEXTS` with `GATEWAY_TOKEN`, gets the same answer as the backend and leaves the opening `("group-redaction", redaction_group, "gateway")`.
- `test_vault_door_client.py`: `embedding_key()` in the wrapped-value test, in the two bad-answer cases (`{}` and `{"key": 1}`) and in `calls`; rename the gateway test to `test_the_gateway_opens_its_models_keys_and_nothing_else`.
- `test_vault_storage.py`: `"/internal/openings/embedding-key": None` in `OPENING_ROUTES`.
- `test_audit_coverage.py`: rename to `test_the_vault_door_has_exactly_its_thirteen_routes` and add `POST /internal/openings/embedding-key`.

Run `RUN tests/executor/test_vault_door.py tests/vault/test_vault_door_client.py tests/security/test_vault_storage.py tests/security/test_audit_coverage.py`; the new cases fail with an unknown purpose and 404 routes.

**Implementation.**

- `crypto.PURPOSES` gets `"embedding-key"`. `sealing.py`: `EMBEDDING_MODEL_ROW = "embedding_model"`.
- `openings.py`: `embedding-key` in `KINDS`; `ALLOWED["gateway"] = frozenset({"model-key", "embedding-key", GROUP_REDACTION})`; in `_read_blob`, the `model-key` case again for `embedding-key` with `EmbeddingModelSettings.api_key` and `EMBEDDING_MODEL_ROW`; the comment above `COLUMNS` names both model keys.
- `vault_door.py`: route `POST /internal/openings/embedding-key` like `model-key`.
- `door.py`: `embedding_key()` like `model_key()`, docstring "The embedding model's key."

`app/executor` must not load LiteLLM: `app/embedding/__init__.py` stays a docstring and `openings.py` imports only `app.embedding.models`. Also run `RUN tests/decision/test_decision_imports.py`. Commit `feat(vault): open the embedding key and let the gateway redact for a group`.

---

## 4. The embedding client and its stub

**Files:** `tests/decision_stub.py`, `tests/embedding_stub.py`, `app/embedding/client.py`, `app/core/litellm_quiet.py`, `app/agents/model_client.py`, `tests/embedding/test_embedding_client.py`.

**The stub.** In `decision_stub.py`, add `def respond(self, body): return self.status, self.answer` and use `status, answer = self.respond(parsed)` in `_handle` (then `json.dumps(answer).encode()`). `tests/embedding_stub.py`:

```python
"""A local stand-in for an embedding model's provider: related words give near numbers, so a text is found by meaning.
Standard library only; the stack runs it as a script with decision_stub.py beside it, on 0.0.0.0:8092."""

import asyncio
import re
import zlib

from decision_stub import DecisionStub

CONCEPTS = (
    {"disk", "space", "storage", "full", "filesystem", "enospc"},
    {"certificate", "tls", "ssl", "https", "expired", "renew"},
    {"database", "listener", "oracle", "ora", "sql", "postgres"},
    {"nginx", "web", "port", "proxy"},
    {"memory", "ram", "swap", "oom"},
)
DIMENSIONS = 16


def numbers(text):
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"[^\W_]+", text.lower()):
        for at, concept in enumerate(CONCEPTS):
            if word in concept:
                vector[at] += 1.0
    # A little of its own for each text, so no answer is all zeros.
    vector[len(CONCEPTS) + zlib.crc32(text.encode()) % (DIMENSIONS - len(CONCEPTS))] += 0.1
    return vector


class EmbeddingStub(DecisionStub):
    """Answers each POST with one embedding per text. `answer` set to a dict answers that instead; a text holding
    `refuse` gets a 400."""

    def __init__(self, host="127.0.0.1", port=0):
        super().__init__(host, port)
        self.answer = None
        self.refuse = None

    def respond(self, body):
        if self.status != 200:
            return self.status, {"error": {"message": "stub", "type": "stub"}}
        if self.answer is not None:
            return 200, self.answer
        texts = [body["input"]] if isinstance(body["input"], str) else body["input"]
        if self.refuse is not None and any(self.refuse in text for text in texts):
            return 400, {"error": {"message": "stub refused", "type": "invalid_request_error"}}
        data = [{"object": "embedding", "index": n, "embedding": numbers(text)} for n, text in enumerate(texts)]
        usage = {"prompt_tokens": 1, "total_tokens": 1}
        return 200, {"object": "list", "model": body.get("model"), "data": data, "usage": usage}


async def main():
    await EmbeddingStub("0.0.0.0", 8092).start()
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
```

**Tests first**, `tests/embedding/test_embedding_client.py`, against the stub with `MODEL = "openai/embed-stub"`:

- One POST, path ending `/embeddings`, `Authorization: Bearer <key>`, body `input` the two texts and `model` `embed-stub`; the answer equals `[numbers(a), numbers(b)]` (compare with `pytest.approx`).
- An answer whose `data` is in reverse order comes back in the order of the texts.
- `hosted_vllm/embed-stub` with key `None` works and the request holds no real key.
- Reasons, each after exactly one request: 401 and 403 `key_refused`, 404 `unknown_model`, 400 `refused`, 429 `rate_limited`, 500 and 503 `provider_error`, `delay` longer than the timeout `too_slow`. A closed port gives `unreachable`.
- `out_of_shape` for: one embedding for two texts, uneven lengths, only zeros, an empty list, 16,001 numbers.
- `caplog` at DEBUG for `app` and the root logger holds neither the key nor the text, for a success and a 500.

Run `RUN tests/embedding/test_embedding_client.py tests/decision tests/agents/test_model_client.py`; it fails on the missing module.

**Implementation.** Move `_never_connected` from `app/agents/model_client.py` unchanged to `app/core/litellm_quiet.py` as `never_connected`, exported in `__all__` and used by both clients. `app/embedding/client.py`:

```python
"""The one place that asks the embedding model, through LiteLLM: one request, no retry. Nothing here logs a text, the
key or an exception's text."""

import asyncio
import math
from collections.abc import Sequence
from typing import Any

from app.core.litellm_quiet import litellm, never_connected

TEST_TIMEOUT_SECONDS = 10.0
MAX_DIMENSIONS = 16_000  # the most a vector column stores


class EmbeddingFailed(Exception):
    """The model gave no usable answer: too_slow, key_refused, unknown_model, refused, rate_limited, unreachable,
    provider_error, out_of_shape, vault_unavailable or error."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def embed(
    model: str, api_base: str | None, key: str | None, texts: Sequence[str], timeout: float
) -> list[list[float]]:
    """One list of numbers per text, in the texts' order, all of one length, or EmbeddingFailed(reason)."""
    try:
        response = await asyncio.wait_for(
            litellm.aembedding(
                model=model,
                input=list(texts),
                api_key=key or None,
                api_base=api_base or None,
                timeout=timeout,
                num_retries=0,
                max_retries=0,
                encoding_format="float",
                drop_params=True,
            ),
            timeout,
        )
    except (TimeoutError, litellm.Timeout):
        raise EmbeddingFailed("too_slow") from None
    except (litellm.AuthenticationError, litellm.PermissionDeniedError):
        raise EmbeddingFailed("key_refused") from None
    except litellm.NotFoundError:
        raise EmbeddingFailed("unknown_model") from None
    except (litellm.BadRequestError, litellm.UnprocessableEntityError):
        raise EmbeddingFailed("refused") from None
    except litellm.RateLimitError:
        raise EmbeddingFailed("rate_limited") from None
    except litellm.APIConnectionError:
        raise EmbeddingFailed("unreachable") from None
    except (litellm.InternalServerError, litellm.ServiceUnavailableError, litellm.APIError) as e:
        raise EmbeddingFailed("unreachable" if never_connected(e) else "provider_error") from None
    except Exception:
        raise EmbeddingFailed("error") from None
    return _read(response, len(texts))


def _read(response: Any, count: int) -> list[list[float]]:
    try:
        data = response.model_dump()["data"]
        vectors = [[float(n) for n in item["embedding"]] for item in sorted(data, key=lambda item: item["index"])]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise EmbeddingFailed("out_of_shape") from None
    lengths = {len(vector) for vector in vectors}
    fits = len(vectors) == count and len(lengths) == 1 and 0 < min(lengths) <= MAX_DIMENSIONS
    if not fits or not all(any(vector) and all(map(math.isfinite, vector)) for vector in vectors):
        raise EmbeddingFailed("out_of_shape")
    return vectors
```

If a wire test shows that this LiteLLM version rejects or ignores one of `max_retries`, `encoding_format` or `drop_params`, drop that argument and keep the tested behaviour: one request, no retry, floats. Commit `feat(embedding): ask an embedding model through LiteLLM`.

---

## 5. The Owner's embedding model routes and Test

**Files:** `app/embedding/{actions,schemas,service,router}.py`, `app/main.py`, `app/audit/catalog.py`, `tests/embedding/test_embedding_model_api.py`, `tests/security/test_audit_coverage.py`, `tests/security/test_canary.py` (`SEALED_COLUMNS`).

**Tests first.** Take `tests/decision/test_decision_model_api.py` as the pattern, with `clean_embedding_model`, `URL = "/api/embedding-model"`, purpose `embedding-key` and `EMBEDDING_MODEL_ROW`. Cover:

- GET before setup: off, no model, `key_set` false, `ready` 0, `total` 0, `last_failure`, `last_failure_at`, `retry_at` null.
- PUT keeps, replaces and removes the key; it is stored sealed; no answer holds it; without a master key 503 `vault_not_ready`.
- `generation` goes up when the model or the API base changes, and not when only the key or the switch changes.
- PUT clears the three state columns, set first as the owner.
- `ready` and `total`: two entries, one passage row of the current version and generation gives 1 of 2; a passage of an older version or generation counts nothing.
- Event `embedding_model.changed` with the change of `enabled`, `model`, `api_base` and detail `{"key": "kept" | "replaced" | "removed"}`.
- Test against `EmbeddingStub`: `{"ok": true, "ms": …, "dimensions": 16, "reason": null}`, and the stub got `SAMPLE_TEXT`. Status 500 gives `ok` false and `provider_error`. A door that refuses connections gives `vault_unavailable`. Not set up gives 409 `embedding_model_not_set_up`. Event `embedding_model.tested` with `{"ok", "reason", "ms", "dimensions"}`.
- An Admin, an Operator and an Auditor get 403 on all three routes.
- `test_audit_coverage.py`: `test_the_embedding_model_routes_declare_their_events`, as for the decision model. `SEALED_COLUMNS` gets `("embedding_model", "api_key")`.

Run `RUN tests/embedding tests/security/test_audit_coverage.py tests/security/test_permission_coverage.py tests/security/test_auth_coverage.py`; it fails with 404s.

**Implementation.** `actions.py`: `EMBEDDING_MODEL_CHANGED = "embedding_model.changed"`, `EMBEDDING_MODEL_TESTED = "embedding_model.tested"`. `schemas.py`: `EmbeddingModelIn` with the fields of `DecisionModelIn` (import `ApiBase` from `app.decision.schemas`); `EmbeddingModelOut` with `enabled, model, api_base, key_set, key_changed_at, updated_at, ready: int, total: int, last_failure: str | None, last_failure_at, retry_at`; `EmbeddingTestOut` with `ok, ms, dimensions: int | None, reason: str | None`.

`service.py` follows `app/decision/service.py`. What differs:

```python
SAMPLE_TEXT = "The disk of the web server is full."


async def _ready(db: AsyncSession, generation: int) -> tuple[int, int]:
    """How many entries are ready, of how many: their current version has passages of this generation."""
    passages = exists().where(
        KbPassage.entry_id == KbEntry.id,
        KbPassage.version == KbEntry.current_version,
        KbPassage.generation == generation,
    )
    counted = select(func.count().filter(passages), func.count()).select_from(KbEntry)
    ready, total = (await db.execute(counted)).one()
    return ready, total


# in put_settings, after `before = _audited(row)`:
    if (body.model, body.api_base) != (row.model, row.api_base):
        row.generation += 1
# and with the other assignments:
    row.last_failure = row.last_failure_at = row.retry_at = None


# test_model asks:
        key = None if row.api_key is None else (await door().embedding_key()).reveal().decode()
        [numbers] = await client.embed(row.model, row.api_base, key, [SAMPLE_TEXT], client.TEST_TIMEOUT_SECONDS)
```

`router.py` is the decision router with `prefix="/embedding-model"`. Include it in `app/main.py` after the decision router. Add `"embedding_model"` to the `agents` category in `app/audit/catalog.py`. Commit `feat(embedding): let the Owner set up and test the embedding model`.

---

## 6. Keyword search and the page's list with excerpts

**Files:** `app/kb/stale.py`, `app/kb/search.py`, `app/kb/service.py`, `app/kb/schemas.py`, `tests/kb/test_keyword_search.py`, `tests/kb/test_service_reads.py`, `tests/kb/test_kb_routes.py`.

**Tests first.** `tests/kb/test_keyword_search.py` reuses the shape of `world` in `test_service_reads.py` and calls `service.list_entries` with `EntryFilters(q=…)`:

- A word only in a body is found; `ORA-12541` finds `… ORA-12541 …` and not `ora … 12541` apart; `nginx` is found in `/var/log/nginx/error.log`.
- `disk nginx` finds only the entry that holds both words.
- Order: a title match before a body match; with equal scores, the newest updated first.
- A rare word counts more: of two entries holding both `server` and one of two other words, `keywords()` scores the entry with the rarer word higher.
- `postgr` still finds the tag `postgres`, and `--` finds a title holding `--` and nothing else.
- An entry of an unseen group is neither found nor counted.
- Excerpts: with `q`, `[p.text for p in item.excerpt if p.match] == ["ORA-12541"]`; without `q`, `excerpt` is `None`.
- 101 matching entries give two pages without a repeat.

`test_service_reads.py`: `q="NGINX"` now gives `[nginx.title, elsewhere.title]`. `test_kb_routes.py`: `GET /api/kb/entries?q=taken` answers `excerpt` as a list of `{"text", "match"}` objects, and the body of `GET /api/kb/entries/{id}` has no `excerpt` key.

Run `RUN tests/kb`; the body searches find nothing.

**Implementation.**

- `app/kb/stale.py`: move `STALE_AFTER` and `is_stale` there, and `_stale` as `stale(now)`; add `fresh(now) -> ColumnElement[bool]`, "a verified entry that is not stale" (`state == 'verified'` and `last_verified_at >= now - STALE_AFTER`). `service.py` imports all of them, so `service.is_stale` stays.
- `app/kb/search.py`:

```python
TITLE_FACTOR = 2.0  # a term in a title counts double

_TITLE = literal_column("'{a}'")


@dataclass(frozen=True)
class Keywords:
    """What a query's terms say of an entry: whether it holds any, all, or a code term, and its keyword score."""

    any: ColumnElement[bool]
    every: ColumnElement[bool]
    code: ColumnElement[bool]
    score: ColumnElement[float]


async def keywords(db: AsyncSession, conditions: Sequence[ColumnElement[bool]], terms: Sequence[Term]) -> Keywords:
    """The terms weighed by how rare each is among the entries of `conditions`. There is at least one term."""
    queries = [func.phraseto_tsquery(SIMPLE, cast(term.text, Text)) for term in terms]
    held = [KbEntry.search.bool_op("@@")(query) for query in queries]
    counted = select(func.count(), *(func.count().filter(holds) for holds in held)).select_from(KbEntry)
    total, *holding = (await db.execute(counted.where(*conditions))).one()
    score: ColumnElement[float] = literal(0.0, Float)
    for query, holds, count in zip(queries, held, holding, strict=True):
        weight = math.log(1 + (total - count + 0.5) / (count + 0.5))
        in_title = func.ts_filter(KbEntry.search, _TITLE, type_=TSVECTOR()).bool_op("@@")(query)
        score = score + case(
            (in_title, literal(weight * TITLE_FACTOR, Float)), (holds, literal(weight, Float)), else_=literal(0.0, Float)
        )
    codes = [holds for holds, term in zip(held, terms, strict=True) if term.code]
    return Keywords(any=or_(*held), every=and_(*held), code=or_(false(), *codes), score=score)
```

- `schemas.py`: `ExcerptPiece(text: str, match: bool)`, `EntryHitOut(EntryOut)` with `excerpt: list[ExcerptPiece] | None = None`, and `EntryPageOut.items: list[EntryHitOut]`.
- `service.py`: rename `_outs` to `outs` (the gateway's tools use it). Take the `q` branch out of `_filtered` into `_named(q)`, the same `or_` of title and tag. `list_entries` becomes:

```python
async def list_entries(db: AsyncSession, access: Access, filters: EntryFilters, page: int) -> EntryPageOut:
    """One page of the entries the person reads that match the filters: newest updated first, or with a text the best
    match first. The text is found when each of its words is in the entry, or all of it is part of the title or a
    tag."""
    now = clock.now()
    conditions = [_readable(access), *_filtered(filters, now)]
    order = [KbEntry.updated_at.desc(), KbEntry.id]
    text = (filters.q or "").strip()
    asked = terms_of(text)
    if asked:
        found = await search.keywords(db, conditions, asked)
        conditions.append(or_(found.every, _named(text)))
        order.insert(0, found.score.desc())
    elif text:
        conditions.append(_named(text))
    query = select(KbEntry).where(*conditions).order_by(*order).limit(PAGE + 1).offset((page - 1) * PAGE)
    entries = list(await db.scalars(query))
    items = await outs(db, access, entries[:PAGE], now)
    bodies = await current_bodies(db, entries[:PAGE]) if text else {}
    hits = [
        EntryHitOut(
            **item.model_dump(),
            excerpt=[ExcerptPiece(text=p.text, match=p.match) for p in excerpt(bodies[item.id], asked)] if text else None,
        )
        for item in items
    ]
    return EntryPageOut(items=hits, has_more=len(entries) > PAGE)


async def current_bodies(db: AsyncSession, entries: Sequence[KbEntry]) -> dict[UUID, str]:
    """The entries' current bodies by entry ID."""
    wanted = [(entry.id, entry.current_version) for entry in entries]
    query = select(KbVersion.entry_id, KbVersion.body).where(tuple_(KbVersion.entry_id, KbVersion.number).in_(wanted))
    return dict((await db.execute(query)).all())
```

Update the comment of `EntryFilters.q`. Commit `feat(kb): search entry bodies and show where the words are`.

---

## 7. Meaning search and the merge

**Files:** `app/kb/search.py`, `tests/kb/test_hybrid_search.py`.

**Tests first.** The helper `prepare(entry, generation=1)` in the test file writes an entry's passages as the owner with `split()` and `embedding_stub.numbers(f"{title}\n\n{passage}")`. `asked(query)` returns `QueryEmbedding(numbers(query), 1)`. Each test calls `search(db, conditions(scope), terms_of(query), embedding, now)`:

- `ORA-12541` puts the entry holding the code first, over three entries about databases that are nearer by meaning.
- `storage is full` finds an entry that says only `No space left on the disk`, with `words=False, meaning=True`.
- A fix in the last section of a runbook of 30 sections is found, and `hit.passage` covers it.
- Two equal entries, one verified and one an agent's unreviewed one that is newer: the verified one comes first. After 181 days the newer one comes first.
- `embedding=None` gives only entries with `words=True`; an entry without passages is found by words only.
- Passages of generation 2, and passages of 8 numbers, are skipped without an error.
- Scope: `groups` limits groups and keeps platform entries; `closed` removes a group for a person who sees all; `servers` keeps linked entries, their groups' entries without a link and platform entries, and drops an entry linked only to another server; `type` and `tags` (each tag must be there) narrow it.

Run `RUN tests/kb/test_hybrid_search.py`; it fails to import `QueryEmbedding`.

**Implementation**, added to `app/kb/search.py`:

```python
RANK_OFFSET = 60  # each part gives 1 / (RANK_OFFSET + rank)
CODE_FACTOR = 2.0  # the keyword part of an entry that holds a code term counts double
VERIFIED_FACTOR = 1.1  # a verified entry that is not stale goes above near equals


@dataclass(frozen=True)
class Scope:
    """Where to search. Platform entries are always in it."""

    groups: frozenset[UUID] | None  # None: every group but `closed`
    closed: frozenset[UUID] = frozenset()
    servers: tuple[Server, ...] = ()
    type: str | None = None
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class QueryEmbedding:
    numbers: list[float]
    generation: int


@dataclass(frozen=True)
class Hit:
    entry_id: UUID
    score: float
    words: bool
    meaning: bool
    passage: tuple[int, int] | None  # the closest passage's place in the body, when meaning search found the entry


def conditions(scope: Scope) -> list[ColumnElement[bool]]:
    platform = KbEntry.server_group_id.is_(None)
    found: list[ColumnElement[bool]] = []
    if scope.groups is not None:
        found.append(or_(platform, KbEntry.server_group_id.in_(scope.groups)))
    elif scope.closed:
        found.append(or_(platform, KbEntry.server_group_id.not_in(scope.closed)))
    if scope.servers:
        linked = select(KbEntryServer.entry_id)
        to_these = linked.where(KbEntryServer.server_id.in_([server.id for server in scope.servers]))
        groups = {server.server_group_id for server in scope.servers}
        unlinked = and_(KbEntry.server_group_id.in_(groups), KbEntry.id.not_in(linked))
        found.append(or_(platform, KbEntry.id.in_(to_these), unlinked))
    if scope.type is not None:
        found.append(KbEntry.type == scope.type)
    if scope.tags:
        found.append(KbEntry.tags.contains(list(scope.tags)))
    return found


async def _nearest(db, conditions, asked: QueryEmbedding, now: datetime) -> list[Row]:
    """Each ready entry's closest passage. A passage with another number of dimensions is never compared: the CASE
    holds whatever order PostgreSQL checks the conditions in."""
    fits = func.vector_dims(KbPassage.embedding) == len(asked.numbers)
    distance = case((fits, KbPassage.embedding.cosine_distance(asked.numbers))).label("distance")
    query = (
        select(
            KbEntry.id, KbEntry.updated_at, fresh(now).label("fresh"), KbPassage.start_at, KbPassage.end_at, distance
        )
        .join(KbPassage, and_(KbPassage.entry_id == KbEntry.id, KbPassage.version == KbEntry.current_version))
        .where(*conditions, KbPassage.generation == asked.generation, fits)
        .distinct(KbEntry.id)
        .order_by(KbEntry.id, distance, KbPassage.number)
    )
    return list((await db.execute(query)).all())


def _ranked(rows: Sequence[Row], value: Callable[[Row], float]) -> Iterator[tuple[int, Row]]:
    """The rows by value, lowest first, with their ranks from 1. Equal values share a rank."""
    rank, last = 0, None
    for place, row in enumerate(sorted(rows, key=value), start=1):
        if value(row) != last:
            rank, last = place, value(row)
        yield rank, row


async def search(db, conditions, terms: Sequence[Term], embedding: QueryEmbedding | None, now: datetime) -> list[Hit]:
    """The entries of `conditions` that hold a term or, with the query's embedding, have a near passage; best first."""
    points: dict[UUID, float] = defaultdict(float)
    seen: dict[UUID, Row] = {}
    by_words: set[UUID] = set()
    places: dict[UUID, tuple[int, int]] = {}
    if terms:
        found = await keywords(db, conditions, terms)
        query = select(
            KbEntry.id, KbEntry.updated_at, fresh(now).label("fresh"), found.score.label("score"), found.code.label("code")
        ).where(*conditions, found.any)
        for rank, row in _ranked((await db.execute(query)).all(), lambda row: -row.score):
            points[row.id] += (CODE_FACTOR if row.code else 1.0) / (RANK_OFFSET + rank)
            seen[row.id] = row
            by_words.add(row.id)
    if embedding is not None:
        for rank, row in _ranked(await _nearest(db, conditions, embedding, now), lambda row: row.distance):
            points[row.id] += 1.0 / (RANK_OFFSET + rank)
            seen[row.id] = row
            places[row.id] = (row.start_at, row.end_at)
    hits = [
        Hit(
            entry_id=entry_id,
            score=score * (VERIFIED_FACTOR if seen[entry_id].fresh else 1.0),
            words=entry_id in by_words,
            meaning=entry_id in places,
            passage=places.get(entry_id),
        )
        for entry_id, score in points.items()
    ]
    return sorted(hits, key=lambda hit: (-hit.score, -seen[hit.entry_id].updated_at.timestamp(), str(hit.entry_id)))
```

Move `TITLE_FACTOR` beside the other ranking constants. `fresh(now)` is NULL for an entry never verified, which is falsy. Commit `feat(kb): merge keyword and meaning search`.

---

## 8. The gateway's embedding model

**Files:** `app/gateway/embedding.py`, `tests/gateway/test_gateway_embedding.py`.

**Tests first**, after `test_gateway_decision.py`, with `clean_embedding_model` and a stand-in door whose `embedding_key()` counts the asks: off gives `None` and no ask; not set up gives `None`; on gives name, base, key and generation; the key is opened again only when `updated_at` moved; a loop's change of `last_failure` does not move it; `OpeningNotFound` gives a model without a key; `VaultUnavailable` raises `EmbeddingFailed` with `vault_unavailable`, and the next call asks again; `embed()` against `EmbeddingStub` returns the numbers and sends the key.

Run `RUN tests/gateway/test_gateway_embedding.py`; the module is missing.

**Implementation.**

```python
"""The gateway's embedding model, built from the Owner's settings (the embedding_model row) at each use. The gateway's
role reads every column of the row but the key; the key comes from the vault door, opened again only when the row's
updated_at moved."""


@dataclass(frozen=True)
class Embedder:
    """The embedding model as the settings said when it was built."""

    name: str
    api_base: str | None
    key: SecretValue | None
    generation: int
    updated_at: datetime

    async def embed(self, texts: Sequence[str], timeout: float) -> list[list[float]]:
        key = None if self.key is None else self.key.reveal().decode()
        return await client.embed(self.name, self.api_base, key, texts, timeout)


class EmbeddingModels:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], vault: Callable[[], VaultDoor] = door) -> None:
        self._sessions = sessions
        self._vault = vault
        self._updated_at: datetime | None = None
        self._key: SecretValue | None = None

    async def model_now(self) -> Embedder | None:
        """None while the model is off or not set up. EmbeddingFailed("vault_unavailable") when the key cannot be had."""
        s = EmbeddingModelSettings
        async with self._sessions() as session:
            query = select(s.enabled, s.model, s.api_base, s.generation, s.updated_at).where(s.id == 1)
            row = (await session.execute(query)).one()
        if not row.enabled or row.model is None:
            return None
        if row.updated_at != self._updated_at:
            try:
                key: SecretValue | None = await self._vault().embedding_key()
            except OpeningNotFound:
                key = None
            except VaultError:
                raise EmbeddingFailed("vault_unavailable") from None
            self._key, self._updated_at = key, row.updated_at
        return Embedder(row.model, row.api_base, self._key, row.generation, row.updated_at)
```

Commit `feat(gateway): read the embedding model's settings and key`.

---

## 9. The loop that keeps passages ready

**Files:** `app/gateway/passage_loop.py`, `app/gateway/__main__.py`, `tests/gateway/test_passage_loop.py`, `tests/gateway/test_gateway_startup.py`.

**Tests first.** The fixture turns the model on at an `EmbeddingStub`, uses `gateway_sessions`, `clean_embedding_model`, `vault_door` and `clock`, and gives `PassageLoop(gateway_sessions, EmbeddingModels(gateway_sessions, vault=lambda: door))`. Tests call `run_pass()`:

- Two entries become ready, oldest update first; each request's texts start with the entry's title; the rows' places cut the body into `split(body)`; a second pass sends nothing.
- A body of more than 32 passages goes in several requests and is stored whole.
- A new version removes the old passages and stores the new ones. A deleted entry is dropped.
- Off, or not set up: no request, and the passages stay. The same model switched on again sends nothing.
- A changed model name (generation 2) prepares every entry again.
- For each of 401, 429, 500 and a silent door: one request at most, `last_failure` is `key_refused`, `rate_limited`, `provider_error`, `vault_unavailable`, and `retry_at` is 30 seconds on. With the clock moved: 60, 120, 240, 300, 300. Before `retry_at`, no request.
- A PUT-like change (`updated_at` moved, state cleared) tries at once and the wait starts again at 30 seconds.
- After a success, the three state columns are NULL.
- `stub.refuse = "poison"`, one such entry of three: the others are ready, `last_failure` is `refused`, `retry_at` is NULL. At the next pass 5 seconds later the refused one is not sent; after 30 seconds it is; after a new version it is sent at once.
- Four refused entries: the pass stops after three requests with a `retry_at`.
- `out_of_shape` stores nothing.
- A race: replace `Embedder.embed` by a function that saves a new version before it answers. Nothing is stored, and the next pass stores version 2.
- While `embed` runs, no gateway transaction is open: read `pg_stat_activity` as the owner for `usename` of the gateway's role and state `idle in transaction`, which gives 0.
- Failure during `run()`: a `run_pass` that raises `OSError` once is followed by another pass (`EVERY_SECONDS` patched to 0.01), and the log holds the error's type and not its text.
- `test_gateway_startup.py`: with `serve_all` patched, `serve([], gateway_sessions)` starts one loop and has cancelled it when it returns.

Run `RUN tests/gateway/test_passage_loop.py tests/gateway/test_gateway_startup.py`; the module is missing.

**Implementation.**

```python
"""The gateway's loop that keeps the knowledge base's passages ready: it splits each entry's current body, has the
embedding model embed the passages, and stores them. One loop runs per gateway process (__main__).

A model that cannot be reached stops the pass; the reason and the next try are saved for the Settings page. An entry
the model refuses waits by itself, so it neither blocks the others nor is sent again every few seconds. Nothing here
logs a title, a body or an exception's text."""

EVERY_SECONDS = 5
FIRST_WAIT = timedelta(seconds=30)
LONGEST_WAIT = timedelta(minutes=5)
PASS_ENTRIES = 50
BATCH = 32  # passages of one request
EMBED_SECONDS = 30.0
REFUSALS = 3  # this many entries refused in a row stop the pass
OF_THE_ENTRY = frozenset({"refused", "out_of_shape"})


@dataclass(frozen=True)
class _Refused:
    version: int
    wait: timedelta
    until: datetime


class PassageLoop:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], models: EmbeddingModels | None = None) -> None:
        self._sessions = sessions
        self._models = models or EmbeddingModels(sessions)
        self._settings_at: datetime | None = None
        self._wait = FIRST_WAIT
        self._refused: dict[UUID, _Refused] = {}

    async def run(self) -> None:
        while True:
            try:
                await self.run_pass()
            except Exception as error:
                logger.warning("the passage loop's pass failed: %s", type(error).__name__)
            await asyncio.sleep(EVERY_SECONDS)

    async def run_pass(self) -> int:
        """Prepares the entries that are not ready, and returns how many became ready."""
        s = EmbeddingModelSettings
        async with self._sessions() as db:
            state = (
                await db.execute(
                    select(s.enabled, s.updated_at, s.generation, s.retry_at, s.last_failure).where(s.id == 1)
                )
            ).one()
        if state.updated_at != self._settings_at:
            self._settings_at, self._wait = state.updated_at, FIRST_WAIT
            self._refused.clear()
        if not state.enabled or (state.retry_at is not None and state.retry_at > clock.now()):
            return 0
        ready, in_a_row, reason = 0, 0, None
        for entry_id, version in await self._waiting(state.generation):
            try:
                model = await self._models.model_now()
                if model is None or model.updated_at != state.updated_at:
                    return ready  # the settings changed: the next pass reads them
                ready += await self._prepare(model, entry_id)
            except EmbeddingFailed as failed:
                reason = failed.reason
                if reason in OF_THE_ENTRY:
                    self._skip(entry_id, version)
                    in_a_row += 1
                if reason not in OF_THE_ENTRY or in_a_row == REFUSALS:
                    await self._save(state.updated_at, reason, clock.now() + self._wait)
                    self._wait = min(self._wait * 2, LONGEST_WAIT)
                    logger.warning("the passage loop stopped its pass reason=%s", reason)
                    return ready
            else:
                in_a_row = 0
                self._refused.pop(entry_id, None)
        if reason is not None:
            await self._save(state.updated_at, reason, None)
        elif state.last_failure is not None and not self._refused:
            await self._save(state.updated_at, None, None)
        self._wait = FIRST_WAIT
        return ready

    async def _waiting(self, generation: int) -> list[tuple[UUID, int]]:
        """The entries to prepare now with their current versions, oldest update first."""
        prepared = exists().where(
            KbPassage.entry_id == KbEntry.id,
            KbPassage.version == KbEntry.current_version,
            KbPassage.generation == generation,
        )
        query = select(KbEntry.id, KbEntry.current_version).where(~prepared).order_by(KbEntry.updated_at, KbEntry.id)
        async with self._sessions() as db:
            rows = [tuple(row) for row in await db.execute(query)]
        current = dict(rows)
        self._refused = {k: r for k, r in self._refused.items() if current.get(k) == r.version}
        now = clock.now()
        due = [row for row in rows if row[0] not in self._refused or self._refused[row[0]].until <= now]
        return due[:PASS_ENTRIES]

    def _skip(self, entry_id: UUID, version: int) -> None:
        before = self._refused.get(entry_id)
        wait = FIRST_WAIT if before is None else min(before.wait * 2, LONGEST_WAIT)
        self._refused[entry_id] = _Refused(version, wait, clock.now() + wait)

    async def _prepare(self, model: Embedder, entry_id: UUID) -> bool:
        """Embeds the entry's current version and stores its passages. No transaction is open while the model works. A
        version or a generation that changed meanwhile throws the result away."""
        current = select(KbVersion.number, KbVersion.title, KbVersion.body).join(
            KbEntry, and_(KbEntry.id == KbVersion.entry_id, KbEntry.current_version == KbVersion.number)
        )
        async with self._sessions() as db:
            version = (await db.execute(current.where(KbEntry.id == entry_id))).one_or_none()
        if version is None:
            return False
        spans = split(version.body)
        texts = [f"{version.title}\n\n{version.body[start:end]}" for start, end in spans]
        numbers: list[list[float]] = []
        for at in range(0, len(texts), BATCH):
            numbers += await model.embed(texts[at : at + BATCH], EMBED_SECONDS)
        if len({len(vector) for vector in numbers}) != 1:
            raise EmbeddingFailed("out_of_shape")
        async with self._sessions() as db:
            locked = select(KbEntry.current_version).where(KbEntry.id == entry_id).with_for_update()
            settings = select(EmbeddingModelSettings.generation).where(EmbeddingModelSettings.id == 1)
            if await db.scalar(locked) != version.number or await db.scalar(settings) != model.generation:
                return False
            await db.execute(delete(KbPassage).where(KbPassage.entry_id == entry_id))
            db.add_all(
                KbPassage(
                    entry_id=entry_id, number=number, version=version.number, generation=model.generation,
                    start_at=start, end_at=end, embedding=vector,
                )
                for number, ((start, end), vector) in enumerate(zip(spans, numbers, strict=True), start=1)
            )
            await db.commit()
        return True

    async def _save(self, settings_at: datetime, reason: str | None, retry_at: datetime | None) -> None:
        """Saves the loop's state, unless the settings changed since the pass read them: a save clears it."""
        s = EmbeddingModelSettings
        at = None if reason is None else clock.now()
        async with self._sessions() as db:
            await db.execute(
                update(s)
                .where(s.id == 1, s.updated_at == settings_at)
                .values(last_failure=reason, last_failure_at=at, retry_at=retry_at)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
```

`split` always answers at least one span, so `numbers` is never empty. In `__main__.py`:

```python
async def serve(servers: list[uvicorn.Server], sessions: async_sessionmaker[AsyncSession] = SessionLocal) -> None:
    await end_interrupted(sessions)
    passages = asyncio.create_task(PassageLoop(sessions).run())
    try:
        await serve_all(servers, "A listener of the gateway stopped, so the gateway stopped.")
    finally:
        passages.cancel()
        with suppress(asyncio.CancelledError):
            await passages
```

Add the loop to the module's docstring. Commit `feat(gateway): keep the knowledge base's passages ready`.

---

## 10. The dispatcher: context for read tools, and what is recorded

**Files:** `app/gateway/dispatch.py`, `app/gateway/main.py`, `tests/gateway/test_dispatch_recorded.py`.

**Tests first**, with tools built in the test and served by `create_app(gateway_settings(), sessions=gateway_sessions, tools={…})`:

- A `run_in` tool gets the `CallContext`, whose `embedding` is an `EmbeddingModels`.
- A tool with `recorded=lambda sent: {"body_length": len(sent.get("body", ""))}`: after a success, refused arguments (an extra field named `canary`) and a refusal, neither the row's `arguments` nor the event holds the body or the word `canary`. The event of the refused arguments lists `["body_length"]`.
- `ToolResult.recorded` is merged into the row's and the event's arguments, and `ToolResult.group_id` sets the event's `server_group_id` without a server target.
- `ToolRefused("entry_not_found", blocked=True, entry_id=…, group_id=…)`: the row is `blocked` with detail `not_visible`, and the event's detail is `{"tool", "reason", "entry_id"}` with the group in its context.
- Without `recorded`, nothing changes: `tests/gateway/test_gateway_record.py` passes untouched.

Run `RUN tests/gateway/test_dispatch_recorded.py tests/gateway/test_gateway_record.py tests/gateway/test_proposals_record.py tests/gateway/test_gateway_disconnect.py`; it fails on the unknown field `run_in`.

**Implementation** in `dispatch.py`:

- `ToolResult`: `counts: dict[str, int | str]`; new `group_id: UUID | None = None` ("the group the call was about, when it named no single server") and `recorded: dict[str, Any] = field(default_factory=dict)` ("what the tool learned of its arguments, kept with them").
- `ToolSpec`: new `run_in: Callable[[AsyncSession, Identity, Any, datetime, CallContext], Awaitable[ToolResult]] | None = None` ("a read tool that needs the call's context has this instead of `run`") and `recorded: Callable[[dict[str, Any]], dict[str, Any]] | None = None` ("what of the arguments as sent is kept in the row and the event; without it, all of them"). `CallContext` is defined below it, so quote the name as `Plan` is.
- `ToolRefused.__init__` takes `entry_id: UUID | None = None, group_id: UUID | None = None` and keeps both.
- `CallContext`: `embedding: "EmbeddingModels | None" = None`, imported under `TYPE_CHECKING`.
- `_Outcome`: `group_id: UUID | None = None` and `recorded: dict[str, Any] = field(default_factory=dict)`, last.
- `refused_outcome`: `group_id=refused.group_id` in both cases; in the blocked one the event names `entry_id` instead of `server_id` when `refused.entry_id` is set.
- `call` passes `context` to `_run`. The parts that change:

```python
    now = datetime.now(UTC)
    kept = sent if spec.recorded is None else spec.recorded(sent)
    async with sessions() as db:
        try:
            outcome = await _outcome(db, identity, spec, sent, kept, now, context)
            arguments = kept | outcome.recorded
            row_id = await _write(
                db, identity, spec.name, arguments, spec.risk_class, outcome, outcome.group_id, source, now=now
            )
            await db.commit()


async def _outcome(db, identity, spec, sent, kept, now, context) -> _Outcome:
    try:
        args = spec.arguments.model_validate(sent)
    except ValidationError as error:
        return invalid_outcome(spec, kept, error)
    try:
        if spec.run_in is None:
            result = await spec.run(db, identity, args, now)
        elif context is None:
            raise RuntimeError(f"{spec.name} needs the call's context")
        else:
            result = await spec.run_in(db, identity, args, now, context)
    except ToolRefused as refused:
        return refused_outcome(spec.name, refused)
    checked = args.model_dump(mode="json", exclude_none=True) if spec.recorded is None else kept
    return _Outcome(
        state="run",
        detail=None,
        action=audit.TOOL_CALL_RUN,
        event_detail={
            "tool": spec.name,
            "arguments": checked | result.recorded,
            **result.counts,
            "truncated": result.truncated,
        },
        server=result.server,
        answer=Answer(True, result.answer),
        group_id=result.group_id,
        recorded=result.recorded,
    )
```

In `main.py`: `app.state.embedding_models = EmbeddingModels(sessions)`, and `embedding=state.embedding_models` in the `CallContext`. Commit `feat(gateway): let a tool use the call's context and say what is recorded`.

---

## 11. kb_search and kb_read

**Files:** `app/gateway/tools/kb.py`, `app/gateway/tools/__init__.py`, `app/agents/acp_names.py`, `tests/kb_tools_helpers.py`, `tests/gateway/test_kb_tools.py`, `tests/gateway/test_gateway_door.py`, `tests/gateway/test_gateway_tools.py`, `tests/security/test_approval_bypass_tools.py`.

**Helpers.** `tests/kb_tools_helpers.py` has the fixture `kb_world` (imported by the test files). It uses `vault_door`, `executor_sessions`, `gateway_sessions` and `clean_embedding_model`, builds `make_inventory()`, points `use_door` at `caller_door(vault_app(executor_sessions), GATEWAY_TOKEN)`, runs an `EmbeddingStub`, serves `create_app(gateway_settings(), sessions=gateway_sessions)` and yields `url`, `inventory`, `stub`. It also has `model_on(stub)` (the owner's UPDATE: on, `openai/embed-stub`, the stub's URL, `updated_at = now()`), `write_entry(group_id, **draft)` (a person's save by an Owner through `save_as`, with the backend's door) and `fill()` (one `PassageLoop(gateway_sessions).run_pass()`).

**Tests first**, over MCP:

- By error code: `kb_search {"query": "ORA-12541"}` puts the right entry first with `matched_by` holding `words`, the code in `excerpt`, and `meaning_search` `off` with the model off.
- With the model on and filled: `storage is full` finds the disk entry with `matched_by == ["meaning"]` and `meaning_search` `on`.
- Status 500, and a `delay` above a patched `QUERY_SECONDS = 0.2`: an answer by words, `meaning_search` `unavailable`, no tool error.
- Each result has exactly the keys `id, title, type, group, servers, tags, state, stale, last_verified_at, updated_at, excerpt, matched_by`. A platform entry's `group` is null.
- `limit` 1 gives one result and `truncated` true in the event; `limit` 21, an empty query, 501 characters, `"--"` and an unknown argument give `invalid_arguments`.
- `servers`, `type` and `tags` narrow; a hidden server gives `server_not_found`, blocked.
- The Owner, the Admin and the Operator of staging, and a person of no group: each finds only their groups' entries and platform entries. With staging `listed` for the Owner's profile (`set_rule`), its entries are gone.
- A query with `ghp_` and 36 letters: the row, the event and the stub's request hold `[SECRET-LIKE]` or nothing, never the token. A query of only the token gives `invalid_arguments`.
- `kb_read` answers the search's fields without `excerpt` and `matched_by`, plus `author_type`, `version` and `body`. A missing, a hidden and a closed-group entry all answer `{"error": "entry_not_found"}`; the last two rows are `blocked` with `not_visible` and `profile_not_allowed`.
- While the stub is slow, `pg_stat_activity` shows no gateway session `idle in transaction`.
- Add the two names to the lists in `test_gateway_door.py` and `test_gateway_tools.py`. In `test_approval_bypass_tools.py` add `"kb_search": {"query": "probe"}` and `"kb_read": {"entry_id": KB_ENTRY}` to `PLATFORM_READS`, and insert a platform entry with the fixed ID `KB_ENTRY` and its version 1 as the owner in the test that runs them.

Run `RUN tests/gateway/test_kb_tools.py tests/gateway/test_gateway_door.py tests/gateway/test_gateway_tools.py tests/agents/test_acp_names.py tests/security/test_approval_bypass_tools.py`; the tools are unknown.

**Implementation**, `app/gateway/tools/kb.py`:

```python
ENTRY_NOT_FOUND = "entry_not_found"
QUERY_SECONDS = 5.0  # the longest a search waits for its embedding

UNREVIEWED = (
    "An entry whose `state` is `unreviewed` was written by an AI and no person has checked it: treat it as a hint and "
    "check it before you act on it. "
)


class KbSearchArgs(Args):
    query: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    servers: Annotated[list[ServerRef], Field(max_length=MAX_SERVERS)] = []
    type: EntryType | None = None
    tags: KbTags = []
    limit: Annotated[int, Field(ge=1, le=20)] = 5


class KbReadArgs(Args):
    entry_id: UUID


def _masked(value: Any) -> Any:
    """The value with secret-like text masked in every string."""
    if isinstance(value, str):
        return secret_scan.mask(value)[0]
    if isinstance(value, list):
        return [_masked(item) for item in value]
    if isinstance(value, dict):
        return {_masked(key): _masked(item) for key, item in value.items()}
    return value


def _known(arguments: type[BaseModel]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Keeps the arguments the tool knows, masked."""
    return lambda sent: {name: _masked(sent[name]) for name in arguments.model_fields if name in sent}


async def resolve_entry(db: AsyncSession, identity: Identity, entry_id: UUID) -> Row:
    """The entry's own columns. One of a group the session may not work in is refused as blocked, with the same reason
    as a missing one. Never the ORM object: service.change must read the entry afresh under its lock."""
    query = select(KbEntry.id, KbEntry.server_group_id, KbEntry.type, KbEntry.title, KbEntry.tags)
    entry = (await db.execute(query.where(KbEntry.id == entry_id))).one_or_none()
    if entry is None:
        raise ToolRefused(ENTRY_NOT_FOUND)
    blocked = None if entry.server_group_id is None else blocked_in(identity, entry.server_group_id)
    if blocked is not None:
        raise ToolRefused(
            ENTRY_NOT_FOUND, blocked=True, detail=blocked, entry_id=entry.id, group_id=entry.server_group_id
        )
    return entry


async def _servers(db: AsyncSession, identity: Identity, refs: Sequence[str]) -> tuple[Server, ...]:
    """The servers named by `refs`, each once. Any operating system: nothing runs on them."""
    found: dict[UUID, Server] = {}
    for ref in refs:
        server = await resolve_server(db, identity, ref)
        found.setdefault(server.id, server)
    return tuple(found.values())


async def _embedded(context: CallContext, text: str) -> tuple[QueryEmbedding | None, str]:
    """The query's embedding and what the answer says of meaning search. A model that is off, silent or slow never
    fails the search."""
    try:
        async with asyncio.timeout(QUERY_SECONDS):
            model = None if context.embedding is None else await context.embedding.model_now()
            if model is None:
                return None, "off"
            [numbers] = await model.embed([text], QUERY_SECONDS)
    except (EmbeddingFailed, TimeoutError) as error:
        logger.warning("kb_search without meaning search reason=%s", getattr(error, "reason", "too_slow"))
        return None, "unavailable"
    return QueryEmbedding(numbers, model.generation), "on"


def _view(entry: EntryOut) -> dict[str, Any]:
    return {
        "id": str(entry.id),
        "title": entry.title,
        "type": entry.type,
        "group": entry.group_name,
        "servers": [server.name for server in entry.servers],
        "tags": entry.tags,
        "state": entry.state,
        "stale": entry.stale,
        "last_verified_at": None if entry.last_verified is None else iso(entry.last_verified.at),
        "updated_at": iso(entry.updated_at),
    }


async def kb_search(
    db: AsyncSession, identity: Identity, args: KbSearchArgs, now: datetime, context: CallContext
) -> ToolResult:
    text = secret_scan.mask(args.query)[0].replace(secret_scan.MARKER, " ")
    terms = terms_of(text)
    if not terms:
        raise ToolRefused(INVALID_ARGUMENTS)
    servers = await _servers(db, identity, args.servers)
    await db.commit()  # nothing written: no transaction stays open while the model works
    embedding, meaning = await _embedded(context, text)
    scope = search.Scope(
        groups=open_groups(identity), closed=identity.closed_groups, servers=servers, type=args.type, tags=tuple(args.tags)
    )
    hits = await search.search(db, search.conditions(scope), terms, embedding, now)
    shown = hits[: args.limit]
    by_id = {entry.id: entry for entry in await db.scalars(select(KbEntry).where(KbEntry.id.in_([h.entry_id for h in shown])))}
    entries = [by_id[hit.entry_id] for hit in shown if hit.entry_id in by_id]
    bodies = await service.current_bodies(db, entries)
    outs = {out.id: out for out in await service.outs(db, identity.access, entries, now)}
    results = []
    for hit in shown:
        if hit.entry_id not in outs or hit.entry_id not in bodies:
            continue  # deleted or changed meanwhile
        pieces = excerpt(bodies[hit.entry_id], terms, hit.passage[0] if hit.passage else 0)
        matched = [name for name, found in (("words", hit.words), ("meaning", hit.meaning)) if found]
        results.append(
            _view(outs[hit.entry_id]) | {"excerpt": "".join(p.text for p in pieces), "matched_by": matched}
        )
    return ToolResult(
        answer={"results": results, "meaning_search": meaning},
        counts={"results": len(results), "meaning_search": meaning},
        truncated=len(hits) > len(shown),
        server=servers[0] if len(servers) == 1 else None,
    )


async def kb_read(db: AsyncSession, identity: Identity, args: KbReadArgs, now: datetime) -> ToolResult:
    await resolve_entry(db, identity, args.entry_id)
    entry = await db.get(KbEntry, args.entry_id)
    [out] = await service.outs(db, identity.access, [entry], now)
    body = (await service.current_bodies(db, [entry]))[entry.id]
    answer = _view(out) | {"author_type": out.author_type, "version": out.current_version, "body": body}
    return ToolResult(answer=answer, counts={"version": out.current_version}, group_id=entry.server_group_id)
```

`current_bodies` must answer `{}` for no entries. The specs, both `RiskClass.PLATFORM_READ`:

- `KB_SEARCH` with `run_in=kb_search`, `recorded=_known(KbSearchArgs)`, description: "Searches the knowledge base: server profiles, runbooks and resolutions of the server groups you work in, and platform entries. Finds exact words such as error codes, and entries of similar meaning. Name `servers` to keep to entries about them. `meaning_search` says whether search by meaning worked; without it, try other words. Read an entry with `kb_read`. " + `UNREVIEWED`.
- `KB_READ` with `run=kb_read`, `recorded=_known(KbReadArgs)`, description: "Reads one knowledge base entry by its ID: its whole text and its current version's number, which `kb_write` needs to change it. " + `UNREVIEWED`.

Add both to `TOOLS` and to `GATEWAY_TOOLS`. Commit `feat(gateway): agents search and read the knowledge base`.

---

## 12. kb_write

**Files:** `app/gateway/tools/kb.py`, `app/gateway/tools/__init__.py`, `app/agents/acp_names.py`, `tests/gateway/test_kb_write.py`, and the tool lists of step 11's three test files.

**Tests first**, with `kb_world`:

- A new resolution for `servers: ["web-1"]`: the answer is `{"id", "version": 1, "state": "unreviewed", "redacted", "masked", "markers"}`; the entry is in staging, linked to web-1, by the agent. With `group: "staging"` and no servers it links none.
- A secret's value of the group in the body is stored as its marker and counted; `ghp_…` is stored as `[SECRET-LIKE]` with `masked` 1.
- A change with only `entry_id`, `base_version`, `body` keeps title, tags and links; with `servers: []` it removes the links; a verified entry becomes unreviewed.
- The Operator's session may write in staging. Production's server gives `server_not_found`, production's group `group_not_found`, production's entry `entry_not_found`, each blocked. The same for a closed group.
- `invalid_arguments`: neither `servers` nor `group`; no `type` or `title` for a new entry; `base_version` without `entry_id`; `entry_id` without `base_version`; `type` or `group` with `entry_id`; `type: "interaction_summary"`.
- Refusals by name: `platform_entry_read_only`, `version_conflict`, `profile_exists`, `profile_needs_one_server`, `unknown_server` (a group with another visible group's server), `servers_in_several_groups` (the Owner, `web-1` and `db-1`), `evidence_unclosed`, `secret_in_tags`, `type_not_writable` (changing an interaction summary). After each, `kb_versions` is unchanged and the row is `failed` with that detail.
- The door refusing connections: `redaction_unavailable` and nothing stored.
- The record. Title, tag and body each hold their own canary. After a success, refused arguments (an extra argument whose name is a canary too) and `version_conflict`, `tool_calls.arguments` and the audit rows hold no canary. The success row's arguments equal `{"entry_id", "type", "group": "staging", "servers": ["web-1"], "title_length", "tags_length", "body_length"}`, and the event holds the same with `version`, `redacted`, `masked`.
- One transaction: events `kb_entry.created` and `tool_call.run` both exist, the first `on_behalf_of` the person; with `dispatch.record` patched to raise `AuditChainBusy`, no entry is stored and the answer is `record_failed`.

Run `RUN tests/gateway/test_kb_write.py`; the tool is unknown.

**Implementation**, added to `tools/kb.py`:

```python
GROUP_NOT_FOUND = "group_not_found"
PLATFORM_READ_ONLY = "platform_entry_read_only"
MAX_NUMBER = 2**31 - 1


class KbWriteArgs(Args):
    """A new entry (type, title, body, and servers or group), or a new version of the entry `entry_id`."""

    type: Literal["server_profile", "resolution", "runbook"] | None = None
    title: Title | None = None
    body: Body
    tags: KbTags | None = None
    servers: Annotated[list[ServerRef], Field(max_length=MAX_SERVERS)] | None = None
    group: ServerRef | None = None
    entry_id: UUID | None = None
    base_version: Version | None = None

    @model_validator(mode="after")
    def _new_or_change(self) -> "KbWriteArgs":
        if self.entry_id is None:
            fits = self.type and self.title and (self.servers or self.group) and self.base_version is None
        else:
            fits = self.base_version is not None and self.type is None and self.group is None
        if not fits:
            raise ValueError("a new entry needs type, title and servers or group; a change entry_id and base_version")
        return self


def recorded_write(sent: dict[str, Any]) -> dict[str, Any]:
    """What is kept of a write as it was sent: which entry, group, type and servers it names, and how long its texts
    are. Never a text: it has not been redacted. Takes any arguments, also ones the schema refuses."""
    kept: dict[str, Any] = {}
    entry_id = sent.get("entry_id")
    if isinstance(entry_id, str) and (parsed := _uuid(entry_id)) is not None:
        kept["entry_id"] = str(parsed)
    if sent.get("type") in WRITABLE_TYPES:
        kept["type"] = sent["type"]
    if isinstance(sent.get("group"), str):
        kept["group"] = _masked(sent["group"])[:255]
    if isinstance(sent.get("servers"), list):
        kept["servers"] = [_masked(ref)[:255] for ref in sent["servers"][:MAX_SERVERS] if isinstance(ref, str)]
    base = sent.get("base_version")
    if type(base) is int and 1 <= base <= MAX_NUMBER:
        kept["base_version"] = base
    for name in ("title", "body"):
        if isinstance(sent.get(name), str):
            kept[f"{name}_length"] = len(sent[name])
    if isinstance(sent.get("tags"), list):
        kept["tags_length"] = sum(len(tag) for tag in sent["tags"] if isinstance(tag, str))
    return kept


async def _group(db: AsyncSession, identity: Identity, ref: str) -> UUID:
    """The group named by `ref`, an ID or a name in any case, refused as resolve_entry refuses an entry."""
    group_id = _uuid(ref)
    condition = ServerGroup.id == group_id if group_id is not None else func.lower(ServerGroup.name) == ref.lower()
    found = await db.scalar(select(ServerGroup.id).where(condition))
    if found is None:
        raise ToolRefused(GROUP_NOT_FOUND)
    blocked = blocked_in(identity, found)
    if blocked is not None:
        raise ToolRefused(GROUP_NOT_FOUND, blocked=True, detail=blocked, group_id=found)
    return found


async def kb_write(db: AsyncSession, identity: Identity, args: KbWriteArgs, now: datetime) -> ToolResult:
    session = await db.get(AgentSession, identity.session_id)
    author = service.AgentAuthor(session=session, person_name=identity.person.name)
    entry = None if args.entry_id is None else await resolve_entry(db, identity, args.entry_id)
    if entry is not None and entry.server_group_id is None:
        raise ToolRefused(PLATFORM_READ_ONLY)
    if entry is not None and entry.type not in service.WRITABLE_TYPES:
        raise ToolRefused("type_not_writable", group_id=entry.server_group_id)
    servers = await _servers(db, identity, args.servers or [])
    if entry is not None:
        group_id = entry.server_group_id
    elif args.group is not None:
        group_id = await _group(db, identity, args.group)
    else:
        groups = {server.server_group_id for server in servers}
        if len(groups) > 1:
            raise ToolRefused(SERVERS_IN_SEVERAL_GROUPS)
        [group_id] = groups
    links = [server.id for server in servers]
    if entry is not None and args.servers is None:
        links = list(await db.scalars(select(KbEntryServer.server_id).where(KbEntryServer.entry_id == entry.id)))
    try:
        if entry is None:
            draft = service.Draft(title=args.title, body=args.body, tags=args.tags or [], server_ids=links)
            saved = await service.create(db, author, group_id, args.type, draft)
        else:
            draft = service.Draft(
                title=entry.title if args.title is None else args.title,
                body=args.body,
                tags=list(entry.tags) if args.tags is None else args.tags,
                server_ids=links,
            )
            saved = await service.change(db, author, entry.id, draft, args.base_version)
    except HTTPException as refused:
        await db.rollback()  # nothing of the write stays: the call's record is written alone
        reason = refused.detail["reason"] if isinstance(refused.detail, dict) else refused.detail
        raise ToolRefused(ENTRY_NOT_FOUND if reason == NOT_FOUND else reason, group_id=group_id) from None
    [out] = await service.outs(db, identity.access, [saved.entry], now)
    return ToolResult(
        answer={
            "id": str(out.id),
            "version": out.current_version,
            "state": out.state,
            "redacted": out.redacted,
            "masked": out.masked,
            "markers": saved.markers,
        },
        counts={"version": out.current_version, "redacted": out.redacted, "masked": out.masked},
        group_id=group_id,
        recorded={
            "entry_id": str(out.id),
            "type": out.type,
            "group": out.group_name,
            "servers": [server.name for server in out.servers],
        },
    )
```

`WRITABLE_TYPES` comes from `app.kb.service`, `NOT_FOUND` from `app.access.deps`, `SERVERS_IN_SEVERAL_GROUPS` from `tools/common.py`, `_uuid` from `tools/servers.py`. `KB_WRITE` has `run=kb_write`, `recorded=recorded_write`, `RiskClass.PLATFORM_READ` and the description: "Writes a knowledge base entry, or a new version of one. Search with `kb_search` first, and change an entry that covers the subject instead of adding another. New entry: `type`, `title`, `body` in Markdown, optional `tags`, and `servers` or `group`. Change: `entry_id`, `base_version` (the version you read), the whole new `body`; `title`, `tags` and `servers` stay as they are when left out. Put server output in fenced blocks that start with ```evidence and the server's name. Never write a secret's value: known ones are replaced by markers. A person reviews every entry you write. After `version_conflict`, read the entry again."

`resolve_server` in `_servers` runs before any write, so a refusal there leaves nothing behind. In `test_approval_bypass_tools.py`, `PLATFORM_READS["kb_write"] = {"type": "resolution", "title": "Probe", "body": "Fixed.", "servers": ["probe-1"]}`. Re-run with the lists' tests. Commit `feat(gateway): agents write knowledge base entries that wait for review`.

---

## 13. Security suites: hidden entries and the canaries

**Files:** `tests/security/test_gateway.py`, `tests/security/test_canary.py`.

These tests guard work that is done, so they may pass at once. For each new check, break the guard once by hand (for example `recorded=None` on `KB_WRITE`), see it fail, and put it back.

- `test_gateway.py`: `test_a_hidden_entry_answers_as_a_missing_one`: for the Operator, `kb_read` and `kb_write` (change) of a production entry answer byte for byte as for a random ID, and `kb_search` for its exact title does not name it. `CALLS` gets `("kb_search", {"query": "canary"})`, so the first canary test covers its answer. Parametrize `test_a_person_disabled…` only if it lists tools.
- `test_canary.py`:
  - `plant_all` gets `embedding_base` (default `https://models.example.com`), a `fresh("embedding-key")` saved with `PUT /api/embedding-model` (`enabled`, `openai/embed-stub`), and `stored["embedding-key"] = Stored("embedding_model", "api_key", 1)`. Add it to the returned canaries and to the expected set of `test_every_kind_is_stored_as_a_sealed_blob`. `pytestmark` gets `clean_embedding_model`.
  - The features test runs an `EmbeddingStub` that `seen` hears, `POST /api/embedding-model/test` in step 7, and in step 8, as the gateway, one `PassageLoop(gateway_sessions).run_pass()` over one entry. It asserts that every `authorization` the stub got is `Bearer <key>` and that there are at least two.
  - Step 10: `asks["embedding-key"] = None`; `callers_allowed` holds sets, `{"ssh-key"}`, `{"ssh-key"}`, `{"model-key", "embedding-key"}`, `{"agent-key"}`, tested with `kind in allowed`. The callers that opened `embedding-key` are `{"backend", "gateway"}`.
  - `test_no_canary_leaks_through_the_kb_tools`: an agent secret of staging, the embedding key and a `ghp_` token. As the gateway, over MCP: `kb_write` with the secret in title and body, also hex and base64, and the token in the body; `kb_write` refused for its arguments with the secret in `title`; `kb_search` with the token in the query; `kb_read`; one loop pass; `kb_search` by meaning. Then `assert_nowhere([secret, key, token], seen)` with the stub heard, and the tool answers searched too.
  - Extend the module's docstring by a sentence for this.

Run `RUN tests/security/test_gateway.py tests/security/test_canary.py tests/security/test_server_paths.py`. Commit `test(security): hidden entries and canaries of the knowledge base tools`.

---

## 14. Frontend: the Embedding model page

**Files:** `src/lib/embedding-model.ts`, `src/components/settings/embedding-model-page.tsx`, `embedding-model-dialog.tsx`, `src/app/(app)/settings/embedding-model/page.tsx`, `settings-tabs.tsx`, `src/lib/auth/messages.ts`, tests `embedding-model-page.test.tsx`, `embedding-model-dialog.test.tsx`, `settings-tabs.test.tsx`.

**Tests first**, after the decision model's tests:

- Not set up: badge `Not set up`, button `Set up`, text "Agents search the knowledge base by words alone."
- On: badge `On`, model, API base (`Provider's own` when null), model key, `Entries ready` with "2 of 5", the amber notice, and `Test`.
- Failing (`last_failure: "unreachable"`, `retry_at` set): badge `Failing`, the reason's sentence, and "Next try …". With `retry_at` null, no next try is shown.
- Off: badge `Off`, no failure line.
- Test: "Answered in 120 ms with 16 numbers."; a failed one with `unreachable` shows "The model could not be reached."
- While entries are not ready and the model is on, the page reads the settings again every 5 seconds with `X-Megoo-Background: 1`, and stops when all are ready (fake timers).
- Dialog: the body of the PUT with a key kept, replaced and removed; the `http://` hint; and, when a set-up model's name or API base is changed, "Every entry is prepared again for the new model. Until then, search by meaning finds only the entries that are ready."
- Tabs: `Embedding model` after `Decision model`.

Run `npx vitest run src/components/settings/__tests__/embedding-model-page.test.tsx src/components/settings/__tests__/embedding-model-dialog.test.tsx src/components/settings/__tests__/settings-tabs.test.tsx`; the imports fail.

**Implementation.** `src/lib/embedding-model.ts`:

```ts
/** The embedding model that search by meaning needs: its settings, as GET /api/embedding-model answers them (never the
 * key), how many entries are ready, and the answer of its Test. */
export type EmbeddingModelSettings = {
  enabled: boolean;
  model: string | null;
  api_base: string | null;
  key_set: boolean;
  key_changed_at: string | null;
  updated_at: string;
  ready: number;
  total: number;
  last_failure: string | null;
  last_failure_at: string | null;
  retry_at: string | null;
};

export type EmbeddingTestResult = { ok: boolean; ms: number; dimensions: number | null; reason: string | null };

export type EmbeddingModelBadge = "on" | "off" | "failing" | "not_set_up";

export function badgeOf(settings: EmbeddingModelSettings): EmbeddingModelBadge {
  if (settings.model === null) return "not_set_up";
  if (!settings.enabled) return "off";
  return settings.last_failure === null ? "on" : "failing";
}

/** Why the model gave no usable answer, one sentence for each reason the backend gives. */
export const FAILURE_TEXT: Record<string, string> = {
  too_slow: "The model did not answer in time.",
  unreachable: "The model could not be reached.",
  key_refused: "The provider refused the model key.",
  unknown_model: "The provider does not know this model.",
  rate_limited: "The provider is getting too many requests.",
  refused: "The provider refused the text. Check the model's name.",
  provider_error: "The provider answered with an error.",
  out_of_shape: "The model's answer was not in the expected shape.",
  vault_unavailable: "The model key could not be read: the vault was not answering.",
  error: "The model could not be asked.",
};
```

The page and the dialog follow `decision-model-page.tsx` and `decision-model-dialog.tsx`, with IDs `embedding-…`, title "Embedding model", dialog description "Search by meaning compares the numbers this model gives for each text. Without it, agents search by words alone.", switch label "Search by meaning", empty model field with the hint "LiteLLM's name: the provider, then the model." and the notice "The text of every knowledge base entry, and every search an agent makes, is sent to this model's provider, for every server group." `messages.ts` gets `embedding_model_not_set_up: "Set up the embedding model first."`.

Re-run, then `npx tsc --noEmit` and `npx eslint` on the changed files. Commit `feat(settings): set up and test the embedding model`.

---

## 15. Frontend: search results on the Knowledge base page

**Files:** `src/lib/kb/api.ts`, `src/components/kb/excerpt.tsx`, `entry-table.tsx`, `entry-filters.tsx`, `kb-page.tsx`, tests `excerpt.test.tsx`, `entry-table.test.tsx`, `entry-filters.test.tsx`, `kb-page.test.tsx`.

**Tests first:**

- `Excerpt` draws a `<mark>` for each piece with `match`, and shows `<b>` in a text as text.
- `EntryTable` with `searched`: the caption "Best match first" and each entry's excerpt under its title; without it, neither.
- `EntryFilters`: placeholder `Search entries…`.
- `KbPage`: with `?q=disk` the caption is shown, without `q` it is not.

Run `npx vitest run src/components/kb/__tests__/excerpt.test.tsx src/components/kb/__tests__/entry-table.test.tsx src/components/kb/__tests__/entry-filters.test.tsx src/components/kb/__tests__/kb-page.test.tsx`; it fails on the missing component and the placeholder.

**Implementation.** `api.ts`: `export type ExcerptPiece = { text: string; match: boolean };`, `export type KbHit = KbEntry & { excerpt: ExcerptPiece[] | null };`, `KbPage.items: KbHit[]`. `excerpt.tsx`:

```tsx
import type { ExcerptPiece } from "@/lib/kb/api";

/** The part of an entry's body a search found, with the words it looked for marked. */
export function Excerpt({ pieces }: { pieces: ExcerptPiece[] }) {
  return (
    <p className="mt-1 max-w-prose text-sm font-normal whitespace-normal text-muted-foreground">
      {pieces.map((piece, i) =>
        piece.match ? (
          <mark key={i} className="rounded-sm bg-amber/30 px-0.5 text-foreground">
            {piece.text}
          </mark>
        ) : (
          <span key={i}>{piece.text}</span>
        ),
      )}
    </p>
  );
}
```

`EntryTable` takes `entries: KbHit[]` and `searched: boolean`, shows `<p className="text-sm text-muted-foreground">Best match first</p>` above the table when `searched`, and `{searched && entry.excerpt && <Excerpt pieces={entry.excerpt} />}` under the link. `KbPage` passes `searched={Boolean(filters.q)}` and types its items `KbHit[]`. Update the docstring of `EntryFilters` ("a text looked for in entries"). If `bg-amber/30` is not a class of the theme, use the one `finding` marks use in the assistant's composer.

Re-run, then `npx tsc --noEmit` and `npx eslint` on the changed files. Commit `feat(kb): show where a search found its words`.

---

## 16. The done-when on the real stack, and the docs

**Files:** `tools/fake-server/docker-compose.stack.yml`, `tests/model_stub.py`, `tests/test_model_stub.py`, `tests/test_stack.py`, `README.md`, `AGENTS.md`.

**Tests first.**

- `tests/test_model_stub.py`: with a person's text `knowledge base: ORA-12541 | storage is full | kb-search-stack`, `served` calls `kb_search` with the first query, `kb_search` with the second, `kb_read` with the first result's ID of the second search, `kb_write` with `{"type": "resolution", "title": "Freed the storage", "body": "Followed the entry.\n\n```evidence\ndf -h: 40%\n```\n", "group": "kb-search-stack"}`, then replies `The knowledge base helped.` Alert evidence still wins, and any other text still gives the tour.
- `tests/test_stack.py`: `test_an_agent_finds_entries_by_code_and_by_meaning_and_writes_one`:
  1. The Owner creates the group `kb-search-stack` and saves the model with `PUT /api/embedding-model` (`openai/embed-stub`, `http://embedding-stub:8092`, a throwaway key). The Test answers `ok`.
  2. An invited Admin of the group (`_invited_client`) writes `Listener refuses connections` (body with `ORA-12541`) and `Old logs` (body `No space left on the disk.`).
  3. `_wait` until `ready == total` on `GET /api/embedding-model`.
  4. The Owner creates a LiteLLM profile at `http://model-stub:8091` as the agent-session check does, and starts a session with `knowledge base: ORA-12541 | storage is full | kb-search-stack`.
  5. `_wait` for the reply. The tool rows are `kb_search, kb_search, kb_read, kb_write`. The first search's first result is the listener entry with `words`; the second's is `Old logs` with `["meaning"]`; both say `meaning_search` `on`; the read's body is the second entry's.
  6. The Admin's `GET /api/kb/review` holds `Freed the storage` as unreviewed, and `GET /api/kb/entries?q=ORA-12541` has the code marked in its excerpt.
  7. The stub's `/received`, read with `exec embedding-stub python -c …`: every `authorization` is the bearer key, compared and never printed.
- Add `("embedding-stub", 8092)` with ID `embedding_stub` to the sandbox reach check.

Run `megoocolab-runner services run stack -- uv run pytest -m stack -k 'finds_entries_by_code or reaches_neither'`; it fails: no such service.

**Implementation.**

- Compose: `embedding-stub` like `decision-stub`, `command: ["python", "/embedding_stub.py"]`, mounting `embedding_stub.py` and `decision_stub.py`, `networks: [model_egress]`, health check on port 8092.
- `model_stub.py`: `kb_tour(seen, asked)`, where `asked` is the part after `knowledge base:` split at `|`. It counts the results by tool ending as `tour` does. The ID comes from `re.search(r'\\*"id\\*":\s*\\*"([0-9a-f-]{36})', text)`, which reads through JSON inside JSON strings. `served` tries the incident, then `kb_tour` when a person's text holds `knowledge base:`, then the tour. Say so in the docstring.
- `README.md`: the gateway asks the vault door for the decision model's and the embedding model's keys and for a group's redaction, and reaches both models on `model_egress`; under Agents and approvals, one item on `kb_search`, `kb_read` and `kb_write` (no approval, every write waits for review, never platform entries); one item on Settings → Embedding model (off at first, which texts go to the provider, a model change prepares every entry again).
- `AGENTS.md`: `embedding-stub` (port 8092) beside `decision-stub`, the model stub's knowledge base tour, the done-when's name, and the canary suite's new kinds.

Re-run the stack command and `RUN tests/test_model_stub.py tests/test_incident.py`. Commit `test(kb): an agent finds, reads and writes entries through the whole stack`.

---

## Final verification

From `backend/`:

1. `megoocolab-runner services run test -- uv run pytest -n auto -q`
2. `megoocolab-runner services run image -- uv run pytest -m docker`
3. `megoocolab-runner services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head'`
4. `megoocolab-runner services run stack -- uv run pytest -m stack`

From the root: `make test-security`, `uv run --project backend pytest tools/release`, `python tools/release/versions.py check`.

From `frontend/`: `npx tsc --noEmit`, `npx eslint src`, `npm test`, `megoocolab-runner services run web -- npm run test:image`.

By a person, before release: both done-when searches with a real local embedding model on the dev stack, since the checks use a stub; and the two pages beside mockup v1.

## Design coverage

| Design | Steps |
|---|---|
| Terms, punctuation, code terms, excerpts, passages | 1 |
| Migration 0040, grants, vector at each save, existing entries filled | 2 |
| `embedding-key`, group redaction for the gateway, never `vault-redaction` | 3 |
| Client: one request, short reasons, shape checks | 4 |
| Routes, Test, events, ready count, generation, wait cleared by a save | 5 |
| Page search, order, excerpts without HTML | 6, 15 |
| Meaning search, merge, code terms, verified lift, server scope, dimensions | 7 |
| Loop: transactions, waits, refusals, races, switched off | 8, 9 |
| Context and recorded arguments | 10 |
| `kb_search`, `kb_read`, masking, `meaning_search`, blocked entries | 11 |
| `kb_write`, refusals by name, record without text, ACP link by name and order | 12 |
| Canary, privileges, hidden entries, coverage suites | 2, 3, 5, 13 |
| Settings page, dialog, tab | 14 |
| Done-when in the stack, README, AGENTS | 16 |
