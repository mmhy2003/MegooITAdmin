# MITA-62 plan: permission-filtered `/api/search`

**Goal:** a signed-in person searches everything they may open with one `GET /api/search`, and gets one ranked list with the matches marked.

**Architecture:** the route reads the person's rights from PostgreSQL. `app/search/query.py` (pure) turns them and the request into one federated Meilisearch search, and `app/search/results.py` (pure) turns the answer into results. A log filter in the backend and one in Caddy replace the value of `q` in log lines.

## For every step

- Work from `backend/`. **RUN** stands for `megoocolab-runner services run test -- uv run pytest -q`. Never run two test commands at once.
- The backend has no linter or type checker. Keep lines to 120 characters and follow the style of the neighbouring files: a docstring that says why, and test names that are sentences.
- Write the test first and watch it fail for the stated reason.
- One step is one commit: the given subject, then a body of plain sentences that says why.
- There is no migration. Never commit `.megoocolab/`.
- C1 to C9 are the code sections at the end of this document.

## File map

| File | Responsibility |
|---|---|
| `backend/app/search/client.py` (change) | `multi_search` |
| `backend/app/search/indexes.py` (change) | `INDEX_OF`, each index's `weight` and `tagged`, version 2 of `servers` and `kb` |
| `backend/app/search/readers.py` (change) | `indexes_of(access)` |
| `backend/app/indexer/{documents,outbox,rebuild,nightly}.py` (change) | take `INDEX_OF` from `app.search.indexes` |
| `backend/app/search/schemas.py` (new) | `SearchIn`, `SearchOut` and their parts |
| `backend/app/search/results.py` (new) | pure: Meilisearch's answer to results |
| `backend/app/search/query.py` (new) | pure: the Meilisearch request, the only place that builds a search filter |
| `backend/app/search/router.py` (new) | the route and its Meilisearch client |
| `backend/app/core/access_log.py` (new) | hides the value of `q` in the access log |
| `backend/app/main.py` (change) | includes the router, closes the client, installs the log filter |
| `caddy/Caddyfile` (change) | hides `q` in Caddy's own log lines |
| `backend/tests/search_world.py` (new) | the people, items and pages moved out of `test_readers_match_pages.py` |
| `backend/tests/search/test_{federation,results,query,search_route}.py` (new) | tests of steps 1, 3, 4 and 5 |
| `backend/tests/security/test_search_access.py` (new) | every role finds exactly what its pages open |
| `backend/tests/test_access_log.py` (new) | the access log |
| `backend/tests/{conftest,socket_helpers,test_stack}.py`, `tests/search/{test_indexes,test_readers}.py`, `tests/indexer/{test_outbox,test_readers_match_pages}.py`, `tests/security/{test_permission_coverage,test_canary}.py` (change) | see the steps |
| `README.md`, `AGENTS.md` (change) | see the steps |

## Choices the design leaves open

- **The last page.** `page * limit` may be at most 1,000. Anything further is a 422.
- **`total`** is the sum of `counts`, so the two never disagree.
- **Times** need an offset (`AwareDatetime`), because a time without one would mean the server's own zone.
- **A match such as `web-01`** may come back from Meilisearch as two matches with a dash between them. They are joined, as in the design's example.
- **Quotes and a leading `-` in the text** keep their Meilisearch meaning (a phrase, a word to leave out). They act only within `q`, never in the filter.
- **Caddy also drops the `Referer` header from its log lines.** The Audit page keeps `q` in its own address, so that header would carry the text.

## Steps

### 1. Prove the federated search against the pinned Meilisearch

**Files:** change `backend/app/search/client.py`; new `backend/tests/search/test_federation.py`.

The design takes several facts from the documentation. This step proves them against Meilisearch v1.60.2 and adds the one client call. Code: **C1**.

**Tests first**, with the `meili_master` fixture and two small indexes, `things` and `events`. Both have `filterableAttributes` of `type` and `readers`; `things` is searchable by `title`, `tags`, `body`:

- `test_federated_results_carry_the_marked_text`: with `highlightPreTag` and `highlightPostTag`, `_formatted.title` holds the marks.
- `test_a_field_that_is_marked_need_not_be_retrieved`: `attributesToRetrieve` is `["id", "title"]` and `attributesToHighlight` is `["title", "body", "tags"]`. `_formatted.body` holds the marks, `_formatted.tags` is a list, and the result itself has no `body`.
- `test_a_cropped_field_keeps_its_match`: a body of 500 words with the match in the middle and `cropLength` 35 comes back short, with the marks.
- `test_the_counts_of_each_type_respect_the_filter_and_not_the_page`: `facetsByIndex` of `{"things": ["type"]}` gives `facetsByIndex.things.distribution.type`. It counts only what the filter lets through, and is the same for limit 1 and limit 20. Use a query of two words where some documents hold only one of them.
- `test_a_weight_moves_an_index_down`: the same title in both indexes; with `events` at 0.5 the one from `things` comes first, and with the weights swapped the other one does.
- `test_paging_reaches_result_1000`: 1,100 documents; offset 980 with limit 20 gives 20 results.
- `test_one_missing_index_fails_the_whole_search`: `MeiliError` with code `index_not_found`.
- `test_a_filter_by_a_field_that_may_not_be_filtered_is_refused`: `MeiliRefused` with code `invalid_search_filter`.
- `test_the_search_key_may_search_federated`: with `indexer_helpers.live_indexes` and the search key, as in `tests/security/test_search_keys.py`.

**Run:** `RUN tests/search/test_federation.py tests/search/test_client.py`. First: `AttributeError: 'Meili' object has no attribute 'multi_search'`. After C1: pass.

**If a fact is wrong,** change the test to what Meilisearch really does and say so in the commit body. If federated results carry no marked text, use the design's fallback: step 4 retrieves the searched fields, and step 3 makes the pieces with `app.kb.terms.terms_of` and `excerpt`. If counts ignore the filter or paging stops before 1,000, stop and report it: the design's answer depends on both.

**Commit:** `feat(search): one request searches several indexes`

### 2. What an index allows, and which indexes a person may use

**Files:** change `backend/app/search/{indexes,readers}.py`, `backend/app/indexer/{documents,outbox,rebuild,nightly}.py`, `backend/tests/search/{test_indexes,test_readers}.py`, `backend/tests/indexer/{test_outbox,test_readers_match_pages}.py`, `AGENTS.md`.

Code: **C2**.

**Tests first:**

- `test_indexes.py`:
  - `servers` and `kb` allow filtering by `tags` and have version 2; the other five do neither and stay at 1.
  - `audit` weighs 0.5 and every other index 1.
  - `set(INDEX_OF.values()) == set(INDEXES)`.
  - The weight is not in `settings()`, so changing it needs no rebuild.
  - The existing test that Meilisearch returns the settings unchanged covers the new setting.
- `test_readers.py`, `indexes_of`:
  - An Owner uses all seven.
  - An Auditor uses all but `users` and `secrets`, also when a group role is stored for them.
  - An Admin uses all but `users`.
  - An Admin without Manage secrets, an Operator and a person without a group use neither `users` nor `secrets`.
  - A person who manages secrets in only one of two groups uses `secrets`.

**Implementation:** move `INDEX_OF` from `documents.py` to `indexes.py` with its content unchanged. `documents.py`, `outbox.py`, `rebuild.py` and `nightly.py` import it from there, and so do the two indexer tests. Leave no `documents.INDEX_OF` behind: `grep -rn 'documents.INDEX_OF' app tests` finds nothing.

In `AGENTS.md`, under "To index a new table", name `INDEX_OF` in item 1 (`app/search/indexes.py`) and remove it from item 2.

**Run:** `RUN -n 4 tests/search tests/indexer`. First: `ImportError` for `INDEX_OF` and `indexes_of`. After: pass.

**Commit:** `feat(search): tags filter a search, and each index has a weight`

### 3. From Meilisearch's answer to results

**Files:** new `backend/app/search/{schemas,results}.py`, `backend/tests/search/test_results.py`.

Code: **C3** and **C4**. Both modules do no I/O.

**Tests first**, with hand-written answers:

- `set(DETAILS) == set(INDEX_OF) == set(get_args(SearchType))`.
- `pieces_of`: text without a mark is one piece; a match at the start, in the middle and at the end; two matches with a space between stay two; `web`, `-`, `01` become one match `web-01`; no piece is empty.
- Text that looks like a mark, such as `<b>` or the marks of another request, stays plain text.
- `fresh_marks()` gives other marks each time.
- `cut`: a long text becomes at most 240 characters plus `…`, and holds the first match; a short one is unchanged; line breaks become spaces.
- The excerpt is the first searched field besides the title that holds a match, in the order of the index's `searchable`. Of a list field it is the first item with a match. It is `None` when only the title matches.
- Each of the nine types gives exactly the details in the design's table, from a document that also holds `readers`, `group_ids` and `body`. None of those three names is anywhere in the answer's `model_dump()`, apart from `excerpt.field` being `body`.
- A detail the document lacks is `None`.
- `updated_at` 1798797600 is `2027-01-01T10:00:00Z`.
- `counts` adds up the indexes and leaves out zeros, and `total` is their sum.
- `nothing(asked)` is an empty answer with the asked page and limit.

**Run:** `RUN tests/search/test_results.py`. First: `ModuleNotFoundError: app.search.results`. After: pass.

**Commit:** `feat(search): a result shows its marked text and the listed details only`

### 4. The one place that builds a search filter

**Files:** new `backend/app/search/query.py`, `backend/tests/search/test_query.py`.

Code: **C5**. It uses `tokens_of` and `indexes_of` (step 2), `SearchIn` (C3), `DETAILS` and `Marks` (C4).

**Tests first.** Build the people as `Access` objects, as `tests/search/test_readers.py` does: an Owner, an Auditor, an Admin, an Admin without Manage secrets, an Operator, a person with two groups and one with none.

- For each person, each of the nine types, and no type: every query's `filter` is a list whose first part is `readers IN [...]` with exactly the person's tokens.
- The asked indexes are `indexes_of(access)`, cut by `type`. Two types of one index give one query.
- `tag` asks only `servers` and `kb`.
- `request_of` is `None` when no index is left: an Operator with `type=secret`, an Auditor with `type=user`, or `tag` with `type=user`.
- With the text `" OR readers = "owner`, the text is in each query's `q`, unchanged. After every `q` is removed, `json.dumps(request)` does not hold it.
- Each narrowing filter gives one more part, exactly: `type IN ["server"]`, `group_ids = "<uuid>"`, `tags = "disk"`, `updated_at >= 1798797600`, `updated_at < 1798797600`. All together give six parts.
- Page 3 with limit 20 is `{"offset": 40, "limit": 20}` in `federation`. No query has `limit`, `offset` or `facets` of its own.
- The query on `audit` weighs 0.5 and every other query 1.
- `attributesToRetrieve` never holds `readers`, `group_ids` or `body`.
- `SearchIn` refuses: an empty `q`, spaces only, 201 characters, an unknown type, the tags `Disk` and `a" OR`, a time without an offset, page 0, limit 51, and page 51 with limit 20. It trims `q` and accepts page 50 with limit 20.

**Run:** `RUN tests/search/test_query.py`. First: `ModuleNotFoundError: app.search.query`. After: pass.

**Commit:** `feat(search): every search carries the filter of the person's rights`

### 5. `GET /api/search`

**Files:** new `backend/app/search/router.py`, `backend/tests/search/test_search_route.py`; change `backend/app/main.py`, `backend/tests/conftest.py`, `backend/tests/security/test_permission_coverage.py`, `AGENTS.md`.

Code: **C6**.

**Tests first.** In `conftest.py`, at the end of `pytest_configure`, set `MEILI_URL` from `TEST_MEILI_URL`, and `MEILI_KEY` to `value(TEST_MEILI_MASTER_KEY, SEARCH)` with an import inside the function. Name both in the file's docstring. Add `"GET /api/search": "the grant filter leaves only what the person may open"` to `ANY_SIGNED_IN`.

In `test_search_route.py`, a fixture `live` opens `live_indexes(meili_master)`, and a helper writes hand-made documents (`id`, `type`, `title`, `readers`, `group_ids`, `updated_at` and more). People sign in with `auth_helpers.signed_in`.

- Without a session: 401.
- A document for `everyone` is found with its marked title. One for `owner` is found by an Owner and not by a person without a group.
- **Ranking:** a server `web-01`, an entry `Disk full on web-01` and 30 audit events titled `server.changed web-01`. The first two results are the server and the entry, in either order.
- **Paging and counts:** 45 documents; pages 1 to 3 hold 20, 20 and 5, no result comes twice, and `total` and `counts` are the same on each page.
- `type`, `group`, `tag`, `since` and `until` each narrow. A document at exactly `until` is left out.
- No index left: 200, an empty list, and the client was not called.
- **Errors**, by overriding the dependency `search_client` on `api._transport.app` with a `Meili` on an `httpx.MockTransport`: no answer, 500, 403, a missing index and a refused filter each give 503 `{"detail": "search_unavailable"}`. So does no client (`None`), and an answer slower than a patched `router.SECONDS = 0.1`. The log holds Meilisearch's code, and neither the searched word nor its message.
- **A 422** for each wrong parameter does not hold the value sent. Use long canary words, not single letters.
- **Nothing is stored:** the number of `audit_log` rows is the same before and after a search.
- **The database connection is given back:** inside the mock's handler, `pg_stat_activity` (read with `owner_session`) shows no session of `megooitadmin_api` that is `idle in transaction`.

In `AGENTS.md`, under "To index a new table", add an item: the route's `SearchType` in `app/search/schemas.py` and the type's `DETAILS` in `app/search/results.py`. Under "What fails when a part is missing", name `search/test_results.py` for it.

**Run:** `RUN tests/search tests/security/test_permission_coverage.py tests/security/test_auth_coverage.py tests/security/test_audit_coverage.py tests/test_settings.py`. First: 404 for the route, and `test_any_signed_in_names_only_real_routes` fails. After: pass.

**Commit:** `feat(search): a person searches everything they may open with one request`

### 6. Every role finds exactly what its pages open

**Files:** new `backend/tests/search_world.py`, `backend/tests/security/test_search_access.py`; change `backend/tests/indexer/test_readers_match_pages.py`, `AGENTS.md`.

This is the task's "done when". It tests steps 2 to 5, so it may pass at once. Prove that it can fail: remove the grant filter from `query.py` for one run, watch it fail, and put the filter back.

**First move, without changing behaviour,** from `test_readers_match_pages.py` to `tests/search_world.py`: `OWNER` … `PEOPLE`, `World`, the fixture `world`, `Reader`, `ids`, every `shown_…` function and `PAGES`. The old file imports what it uses, with `# noqa: F401  (world is a fixture)` as for `kb_world`. Two additions: `World` gets `groups: dict[str, ServerGroup]` with `one` and `two`, and `web-01` gets `tags=("web",)`.

**Then the suite.** The fixture `indexed` and the helper `everything` are in **C7**.

- `test_each_person_finds_exactly_what_their_pages_open`: a subtest per person and index. Each person searches for the text of every document of every index, page after page. What they found is what the page opens. No result has the key `readers` or `group_ids`.
- `test_every_type_is_found_by_somebody`: the Owner's results hold all nine types.
- `test_no_filter_and_no_text_adds_a_result`: for each person, the texts `web-01`, `" OR readers = "owner`, `web" OR readers EXISTS OR type = "user` and `readers IN [owner]`, each without a filter and with every type, both groups, a random group ID, the tag `web`, and a `since` and an `until`. Each answer is 200 and holds only what the person's pages open.
- `test_a_hidden_group_answers_as_a_missing_one`: for the Operator, `group` of group two and a random ID give the same empty answer.
- `test_a_removed_role_ends_what_a_search_finds`: an Admin finds their group's server; after their `role_grants` row is deleted as the owner, the next search doesn't, with the index unchanged.

In `AGENTS.md`, add `search-access` to the list of security suites, with one sentence on what it checks.

**Run:** `RUN tests/security/test_search_access.py tests/indexer/test_readers_match_pages.py`. First: `ModuleNotFoundError: search_world`. After: pass.

**Commit:** `test(search): every role finds exactly what its pages open`

### 7. The backend's access log hides the search text

**Files:** new `backend/app/core/access_log.py`, `backend/tests/test_access_log.py`; change `backend/app/main.py`, `backend/tests/socket_helpers.py`.

Code: **C8**.

**Tests first:**

- Pure, `hide_search_text`:
  - `/api/search?q=disk&page=2` becomes `/api/search?q=[hidden]&page=2`.
  - `q` in the middle, given twice, empty (`q=`), and written `%71=disk` are all hidden.
  - `/api/x?query=disk&tag=q`, a path without a query, and `?q` alone stay as they are.
- With a real Uvicorn server: give `socket_helpers.serving` a keyword `log_level: str = "warning"` and call it with `"info"`. After the server has started, put a handler that keeps `record.getMessage()` on the logger `uvicorn.access`, and take it off at the end.
  - Ask `/api/search`, `/api/audit/events` and `/api/kb/entries` with `q=zebra…` and a session cookie. Each line holds `q=[hidden]` and no line holds the word.
  - The line of `/api/health?page=2` holds `page=2`, which proves that Uvicorn writes the full address.
- The filter is still there after `logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)`, and two calls of `create_app()` leave only one.

`create_app()` calls `hide_search_text_in_access_log()` first. Uvicorn sets up logging before it imports the app, and a logging config keeps a logger's filters.

**Run:** `RUN tests/test_access_log.py tests/test_health.py`. First: `ModuleNotFoundError: app.core.access_log`. Before the filter is installed, the server test shows the word in the log. After: pass.

**Commit:** `feat(search): the access log never holds what a person searched for`

### 8. The canary suite searches too

**Files:** change `backend/tests/security/test_canary.py`, `AGENTS.md`.

- In `test_no_canary_leaks_through_the_index`, after the checks of the indexed documents: an Owner signs in through the API (`signed_in`, watched with `seen.watch`) and searches for `database`, `mysql`, `please` and `Rotated`. The answers together hold the marker `[REDACTED:INDEXED_CANARY]`. Add `api_answers` to the places of the final `assert_nowhere`.
- In `test_no_canary_leaks_through_any_feature`, as part 11 and before `assert_nowhere`: an Owner signs in, watched, and searches with limit 50 for `canary`, `web`, `disk` and `server`. Each answer is 200, and at least one has results.
- Never search for a canary's value here: the test's own HTTP client logs the address it asks, and `log_records` is a place to look.
- Add the searches to the file's docstring, and one sentence to the canary suite's text in `AGENTS.md`.

The suite tests what steps 3 to 5 built, so it may pass at once. Prove that it can fail: for one run, search for `elsewhere` only and watch the marker check fail.

**Run:** `RUN tests/security/test_canary.py`. After: pass.

**Commit:** `test(search): no canary comes back from a search`

### 9. Caddy's log lines, the stack checks and the README

**Files:** change `caddy/Caddyfile`, `backend/tests/test_stack.py`, `README.md`, `AGENTS.md`.

Code: **C9**.

**Tests first**, in `test_stack.py`:

- `test_a_server_created_through_caddy_is_found_by_a_search`, after `test_make_reindex_succeeds`: `_indexed_server(owner, "search-route", "hawthorn")`, then `GET /api/search?q=hawthorn&type=server`. The first result is that server, its title has a piece with `match` true, and `counts` is `{"server": 1}`.
- `test_no_container_log_holds_a_searched_word`, after `test_the_indexer_stays_healthy_while_meilisearch_is_down`:
  1. Make a word of `zebra` and random hex.
  2. Search for it on `/api/search`, `/api/audit/events` and `/api/kb/entries`, each with a `Referer` header whose address holds `q=<word>`. Each answers 200.
  3. Stop the backend with `_compose("stop", "backend")`, and search again through Caddy with the same header. The answer is 502.
  4. In `finally`, start the backend and wait up to 120 seconds until `_running("backend")` is healthy.
  5. The logs (`_container_logs()`) do not hold the word. They do hold `q=[hidden]` (the backend's line) and `q=%5Bhidden%5D` (Caddy's line, which its filter encodes). Compute each test outside the assert, as the canary check does, so pytest doesn't print the logs.

Then change the Caddyfile. `test_caddy_accepts_the_caddyfile_and_finds_nothing_to_reformat` checks its syntax and format: indent with tabs.

**README.md**, "The search index": the sentence "No page searches it yet: the search box comes later" becomes: `GET /api/search` answers each person with what they may open, and the search box comes later. Add: searches are not stored, and the logs of the backend and Caddy show `[hidden]` in place of the search text. A proxy in front of Caddy may log full addresses, the search text included, so turn that off there. In "Upgrade", add: after this upgrade the indexer rebuilds two indexes by itself, and until then only a search with a tag answers that search is unavailable.

**AGENTS.md**, "Stack": one sentence on the two new checks.

**Run:** `megoocolab-runner services run stack -- uv run pytest -m stack -k 'found_by_a_search or searched_word or caddyfile'`. First: the searched word is in Caddy's error line. After: pass.

**Commit:** `feat(search): no log of the stack holds what a person searched for`

## Final verification

From `backend/`:

```
megoocolab-runner services run test -- uv run pytest -q -n auto
megoocolab-runner services run image -- uv run pytest -m docker
megoocolab-runner services run stack -- uv run pytest -m stack
```

From the repository root: `make test-security` and `uv run --project backend pytest tools/release`.

Check the number of tests that ran, not only the exit status. The frontend is unchanged.

## Where each part of the design is built

| Design | Step |
|---|---|
| Facts to prove first | 1, and 7 and 9 for the logs |
| Indexes a person may use, tags, weight | 2 |
| Answer, excerpt, details, random marks | 3 |
| Grant filter, narrowing filters, text only in `q` | 4 |
| Route, 503, 422, limits, nothing stored, connection given back | 5 |
| Every role, no widening, rights change | 6 |
| Backend log, Caddy log, README | 7, 9 |
| Permission list, canary suite, stack | 5, 8, 9 |

## Code

### C1. `app/search/client.py`

After `search`:

```python
    async def multi_search(self, body: dict) -> dict:
        """One search over several indexes. When one of its queries fails, all of it fails."""
        return await self._ask("POST", "/multi-search", json=body)
```

### C2. `app/search/indexes.py` and `readers.py`

```python
@dataclass(frozen=True)
class Index:
    name: str
    version: int
    searchable: tuple[str, ...]  # the most important first
    tagged: bool = False  # its documents have tags to filter by
    weight: float = 1.0  # moves its results up or down in a search of several indexes; no rebuild needed

    def settings(self) -> dict:
        tags = ["tags"] if self.tagged else []
        return {
            "searchableAttributes": list(self.searchable),
            "filterableAttributes": ["type", "readers", "group_ids", "updated_at", *tags],
            "sortableAttributes": ["updated_at"],
        }
```

- `servers` and `kb` become version 2 with `tagged=True`. `audit` gets `weight=0.5`, with the comment: almost everything done to a server writes an event that names it.
- `INDEX_OF` follows `INDEXES`, with the comment `# The index that holds each type of document.`

```python
def indexes_of(access: Access) -> list[str]:
    """The indexes that may hold something for the person: only Owners find people, and only those who manage secrets
    find secrets. The reader lists still decide about each document."""
    left_out = set()
    if not access.is_owner:
        left_out.add("users")
        if not any(access.allows(Permission.MANAGE_SECRETS, group_id) for group_id in access.groups):
            left_out.add("secrets")
    return [name for name in INDEXES if name not in left_out]
```

### C3. `app/search/schemas.py`

```python
"""The request and the answer of /api/search."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints, model_validator

from app.inventory.server_schemas import TAG_PATTERN
from app.kb.schemas import ExcerptPiece

SearchType = Literal[
    "server", "server_group", "kb_entry", "agent_session", "remote_session", "proposal", "secret", "user",
    "audit_event",
]  # = indexes.INDEX_OF
REACH = 1000  # the last result a page may hold


class SearchIn(BaseModel):
    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    type: list[SearchType] = []
    group: UUID | None = None
    tag: Annotated[str, StringConstraints(pattern=TAG_PATTERN)] | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None  # not included
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=20, ge=1, le=50)

    @model_validator(mode="after")
    def within_reach(self) -> Self:
        if self.page * self.limit > REACH:
            raise ValueError(f"a search reaches no further than result {REACH}")
        return self


class ExcerptOut(BaseModel):
    field: str
    pieces: list[ExcerptPiece]


class ResultOut(BaseModel):
    type: SearchType
    id: str
    title: list[ExcerptPiece]
    excerpt: ExcerptOut | None  # None when only the title matches
    details: dict[str, Any]  # results.DETAILS
    updated_at: datetime


class SearchOut(BaseModel):
    items: list[ResultOut]
    total: int
    counts: dict[SearchType, int]  # every match of the filters, not only this page's
    page: int
    limit: int
```

### C4. `app/search/results.py`

```python
"""Turns Meilisearch's answer into results: the marked text as pieces, never as HTML, and only the listed details. A
document's other fields, its reader list among them, never leave the backend. Pure, but for the random marks."""

import re
import secrets
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from app.kb.terms import EXCERPT, LEAD, Piece
from app.search.indexes import INDEX_OF, INDEXES
from app.search.schemas import ExcerptOut, ExcerptPiece, ResultOut, SearchIn, SearchOut

DETAILS: dict[str, tuple[str, ...]] = {
    "server": ("address", "os", "role", "group", "tags"),
    "server_group": ("description",),
    "kb_entry": ("kind", "tags", "servers"),
    "agent_session": ("person", "servers"),
    "remote_session": ("person", "servers", "account"),
    "proposal": ("state", "servers"),
    "secret": ("kind", "env_var"),
    "user": ("email", "role", "disabled"),
    "audit_event": ("actor", "action", "result"),
}
_SPACE = re.compile(r"\s+")
_JOINT = re.compile(r"[^\w\s]|_")  # the one mark between two matches that are one word to a person: web-01


@dataclass(frozen=True)
class Marks:
    """What Meilisearch puts around a match."""

    before: str
    after: str


def fresh_marks() -> Marks:
    """Random for each request, so no document can hold them."""
    token = secrets.token_hex(16)
    return Marks(f"<{token}>", f"</{token}>")


def _joined(pieces: list[Piece]) -> list[Piece]:
    out: list[Piece] = []
    for piece in pieces:
        if piece.match and out:
            if out[-1].match:
                piece = Piece(out.pop().text + piece.text, True)
            elif len(out) > 1 and out[-2].match and _JOINT.fullmatch(out[-1].text):
                joint, left = out.pop(), out.pop()
                piece = Piece(left.text + joint.text + piece.text, True)
        out.append(piece)
    return out


def pieces_of(text: str, marks: Marks) -> list[Piece]:
    first, *marked = text.split(marks.before)
    pieces = [Piece(first, False)]
    for part in marked:
        match, _, rest = part.partition(marks.after)
        pieces += [Piece(match, True), Piece(rest, False)]
    return _joined([piece for piece in pieces if piece.text])


def cut(pieces: Sequence[Piece]) -> list[Piece]:
    """About EXCERPT characters on one line, from a little before the first match."""
    flat = [Piece(_SPACE.sub(" ", piece.text), piece.match) for piece in pieces]
    first = 0
    for piece in flat:
        if piece.match:
            break
        first += len(piece.text)
    start = max(0, first - LEAD)
    end, at, out = start + EXCERPT, 0, []
    for piece in flat:
        part = piece.text[max(0, start - at) : max(0, end - at)]
        at += len(piece.text)
        if part:
            out.append(Piece(part, piece.match))
    if start > 0:
        out.insert(0, Piece("…", False))
    if at > end:
        out.append(Piece("…", False))
    return out


def _out(pieces: Sequence[Piece]) -> list[ExcerptPiece]:
    return [ExcerptPiece(**asdict(piece)) for piece in pieces]


def _excerpt(type_: str, formatted: dict, marks: Marks) -> ExcerptOut | None:
    for name in INDEXES[INDEX_OF[type_]].searchable:
        if name == "title":
            continue
        value = formatted.get(name)
        for text in value if isinstance(value, list) else [value]:
            if isinstance(text, str) and marks.before in text:
                return ExcerptOut(field=name, pieces=_out(cut(pieces_of(text, marks))))
    return None


def _result(found: dict, marks: Marks) -> ResultOut:
    formatted = found["_formatted"]
    return ResultOut(
        type=found["type"],
        id=found["id"],
        title=_out(pieces_of(formatted["title"], marks)),
        excerpt=_excerpt(found["type"], formatted, marks),
        details={name: found.get(name) for name in DETAILS[found["type"]]},
        updated_at=datetime.fromtimestamp(found["updated_at"], UTC),
    )


def answer_of(found: dict, asked: SearchIn, marks: Marks) -> SearchOut:
    counts: Counter[str] = Counter()
    for facets in found["facetsByIndex"].values():
        counts.update({name: n for name, n in facets["distribution"].get("type", {}).items() if n})
    return SearchOut(
        items=[_result(one, marks) for one in found["hits"]],
        total=counts.total(), counts=dict(counts), page=asked.page, limit=asked.limit,
    )


def nothing(asked: SearchIn) -> SearchOut:
    return SearchOut(items=[], total=0, counts={}, page=asked.page, limit=asked.limit)
```

### C5. `app/search/query.py`

```python
"""Turns a person's rights and what they asked into one search of Meilisearch. The only place that builds a search
filter: the grant filter is the first part of every query's, and the person's text goes into `q` alone. Pure."""

import json
from collections.abc import Sequence

from app.access.permissions import Access
from app.search.indexes import INDEX_OF, INDEXES, Index
from app.search.readers import indexes_of, tokens_of
from app.search.results import DETAILS, Marks
from app.search.schemas import SearchIn

ALWAYS = ("id", "type", "title", "updated_at")
CROP_WORDS = 35  # about an excerpt's length; results.cut() does the rest


def _listed(values: Sequence[str]) -> str:
    return json.dumps(list(values))


def _types(index: str, asked: SearchIn) -> list[str]:
    """The types of the index that the person asked for; all of them when they named none."""
    return [name for name, of in INDEX_OF.items() if of == index and (not asked.type or name in asked.type)]


def _filter(access: Access, asked: SearchIn, types: Sequence[str]) -> list[str]:
    """Every part must hold. What a person picks can only remove results. Each value is a fixed word, an ID, a number
    or a tag that matches TAG_PATTERN, so none can end its own part."""
    parts = [f"readers IN {_listed(tokens_of(access))}"]
    if asked.type:
        parts.append(f"type IN {_listed(types)}")
    if asked.group is not None:
        parts.append(f'group_ids = "{asked.group}"')
    if asked.tag is not None:
        parts.append(f'tags = "{asked.tag}"')
    if asked.since is not None:
        parts.append(f"updated_at >= {int(asked.since.timestamp())}")
    if asked.until is not None:
        parts.append(f"updated_at < {int(asked.until.timestamp())}")
    return parts


def _query(index: Index, access: Access, asked: SearchIn, marks: Marks) -> dict:
    types = _types(index.name, asked)
    details = dict.fromkeys(name for type_ in types for name in DETAILS[type_])
    return {
        "indexUid": index.name,
        "q": asked.q,
        "filter": _filter(access, asked, types),
        "attributesToRetrieve": [*ALWAYS, *details],
        "attributesToHighlight": list(index.searchable),
        "attributesToCrop": [name for name in index.searchable if name != "title"],
        "cropLength": CROP_WORDS,
        "highlightPreTag": marks.before,
        "highlightPostTag": marks.after,
        "federationOptions": {"weight": index.weight},
    }


def request_of(access: Access, asked: SearchIn, marks: Marks) -> dict | None:
    """The body of one federated search, or None when no index is left to ask."""
    names = [
        name for name in indexes_of(access)
        if _types(name, asked) and (asked.tag is None or INDEXES[name].tagged)
    ]
    if not names:
        return None
    return {
        "federation": {
            "offset": (asked.page - 1) * asked.limit,
            "limit": asked.limit,
            "facetsByIndex": {name: ["type"] for name in names},
        },
        "queries": [_query(INDEXES[name], access, asked, marks) for name in names],
    }
```

### C6. `app/search/router.py` and `app/main.py`

```python
"""GET /api/search: one ranked list of what the person may open. Nothing about a search is stored, and a failure logs
Meilisearch's code alone, never the text."""

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request

from app.access.deps import CurrentAccess
from app.core.config import get_settings
from app.core.db import DbSession
from app.core.routes import NoInputRoute
from app.search.client import Meili, MeiliError, MeiliUnavailable
from app.search.query import request_of
from app.search.results import answer_of, fresh_marks, nothing
from app.search.schemas import SearchIn, SearchOut

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/search", tags=["search"], route_class=NoInputRoute)
SECONDS = 3.0  # the longest a search waits for Meilisearch


def search_client(request: Request) -> Meili | None:
    """The app's one client, made at the first search: a new one each time would load the TLS certificates again. None
    without Meilisearch's settings."""
    state, settings = request.app.state, get_settings()
    if getattr(state, "meili", None) is None:
        if not settings.meili_url or not settings.meili_key:
            return None
        state.meili = Meili(settings.meili_url, settings.meili_key, timeout=SECONDS)
    return state.meili


async def close_search_client(app: FastAPI) -> None:
    meili = getattr(app.state, "meili", None)
    if meili is not None:
        await meili.close()


@router.get("")
async def search(
    db: DbSession,
    access: CurrentAccess,
    asked: Annotated[SearchIn, Query()],
    meili: Annotated[Meili | None, Depends(search_client)],
) -> SearchOut:
    # No guard: the grant filter leaves only what the person may open.
    await db.commit()  # the rights are read: no connection is held while Meilisearch works
    marks = fresh_marks()
    request = request_of(access, asked, marks)
    if request is None:
        return nothing(asked)
    try:
        if meili is None:
            raise MeiliUnavailable("not_configured")
        async with asyncio.timeout(SECONDS):
            found = await meili.multi_search(request)
    except (MeiliError, TimeoutError) as error:
        code = error.code if isinstance(error, MeiliError) else "timeout"
        logger.warning("Meilisearch did not answer a search: %s", code)
        raise HTTPException(503, "search_unavailable") from None
    return answer_of(found, asked, marks)
```

In `main.py`: import `router as search_router` and `close_search_client`, call `api.include_router(search_router)` after `kb_router`, and `await close_search_client(app)` in the lifespan's `finally`, after the loop that cancels the tasks.

### C7. `tests/security/test_search_access.py`, the fixture and the helper

```python
@pytest.fixture
async def empty_outbox(clean_auth):
    await forget_outbox()


@dataclass(frozen=True)
class Searcher:
    browser: AsyncClient
    opened: dict[str, set[str]]  # by index: the IDs the person's pages open


@dataclass(frozen=True)
class Indexed:
    people: dict[str, Searcher]
    texts: list[str]  # searched one after the other, they find every document


@pytest.fixture
async def indexed(empty_outbox, api, clock, world, meili_master, indexer_sessions):
    """Everyone signed in, with what their pages open, once everything is in the indexes. Signing in and a page that
    refuses write events, so the events are read after both and before the indexing."""
    async with AsyncExitStack() as stack:
        readers, opened = {}, {}
        for name in PEOPLE:
            access = (await person_author(world.users[name])).access
            db = await stack.enter_async_context(SessionLocal())
            browser = await stack.enter_async_context(other_client(api))
            await sign_in(browser, clock, world.totp[name], email=f"{name}@example.com")
            readers[name] = Reader(access, db, browser)
        for name, reader in readers.items():
            opened[name] = {index: await shown(reader) for index, shown in PAGES.items() if index != "audit"}
        for name, reader in readers.items():
            opened[name]["audit"] = await shown_events(reader)
        async with live_indexes(meili_master) as meili:
            await drained(Outbox(indexer_sessions, meili))
        texts = set()
        for index in INDEXES:
            page = await meili_master._ask("GET", f"/indexes/{index}/documents", params={"limit": 1000})
            # A session without a message has no title: its person's name finds it.
            texts |= {document["title"] or document["person"] for document in page["results"]}
        people = {name: Searcher(reader.browser, opened[name]) for name, reader in readers.items()}
        yield Indexed(people, sorted(texts))


async def everything(browser: AsyncClient, q: str, **params) -> list[dict]:
    """The results of every page."""
    items, page = [], 1
    while True:
        answer = await browser.get("/api/search", params={"q": q, "limit": 50, "page": page, **params})
        assert answer.status_code == 200, answer.text
        body = answer.json()
        items += body["items"]
        if not body["items"] or len(items) >= body["total"]:
            return items
        page += 1
```

### C8. `app/core/access_log.py`

```python
"""Hides what a person searched for in Uvicorn's access log, which holds the full address of every request. Every page
sends its search text as `q`."""

import logging
from urllib.parse import unquote_plus

HIDDEN = "[hidden]"


def _hidden(part: str) -> str:
    name, equals, _ = part.partition("=")
    return f"{name}={HIDDEN}" if equals and unquote_plus(name) == "q" else part


def hide_search_text(address: str) -> str:
    path, mark, query = address.partition("?")
    return path + mark + "&".join(_hidden(part) for part in query.split("&"))


class HideSearchText(logging.Filter):
    """Rewrites the record's arguments: the address is one of them."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(hide_search_text(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True


def hide_search_text_in_access_log() -> None:
    """Once per process. A logging config set later keeps a logger's filters."""
    log = logging.getLogger("uvicorn.access")
    if not any(isinstance(one, HideSearchText) for one in log.filters):
        log.addFilter(HideSearchText())
```

### C9. `caddy/Caddyfile`, the global block

```
{
	auto_https off
	# Caddy logs a request it cannot pass on, with its full address. What a person searched for is never logged: q is
	# hidden, and the Referer header, which holds the address of the page, is left out.
	log {
		format filter {
			wrap json
			fields {
				request>uri query {
					replace q [hidden]
				}
				request>headers>Referer delete
			}
		}
	}
	servers {
		# Trust X-Forwarded-* headers from the upstream proxy
		trusted_proxies static private_ranges
	}
}
```

If `caddy validate` refuses this form, read the pinned image's own help and the log filter's documentation, and keep the two effects: `q` replaced, `Referer` gone.
