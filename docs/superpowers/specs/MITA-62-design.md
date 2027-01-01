# MITA-62: Permission-filtered `/api/search`

## Goal

A signed-in person can search everything they may open with one request, `GET /api/search`, and gets one ranked list with the matches marked. Nothing changes on screen yet: the search box and the results page are MITA-63 and build on this route.

## Terms

| Term | Meaning | Avoid |
|---|---|---|
| **Result** | One item found, such as a server or an audit event. | hit |
| **Type** | What kind of item a result is: `server`, `server_group`, `kb_entry`, `agent_session`, `remote_session`, `proposal`, `secret`, `user` or `audit_event`. | category |
| **Reader list** | The field `readers` on each document in Meilisearch, naming who may find it (MITA-61). | ACL |
| **Grant filter** | The condition the backend always adds: the reader list must name this person. | permission query |
| **Narrowing filter** | A filter the person picks. It can only remove results, never add any. | search filter |
| **Weight** | A number that moves one type's results up or down in the list. It hides nothing. | boost |
| **Access log** | The backend's line per request, which `docker logs` shows. | request log |

## Decisions

No decision here is hard to reverse.

**Chosen by the owner**

- **One ranked list, with audit events weighted down.** Audit events start at weight 0.5 and every other type at 1. A list where all types count the same lost because audit events would crowd out the rest. A short list per type lost because it has no overall ranking and needs its own paging per type.
- **All four narrowing filters and paging now**: type, server group, tag and date. MITA-63 then needs only screens.
- **Search text is hidden in the logs for every page**, so Audit and knowledge base searches are covered too. The route stays `GET`.

**Routine choices**

- **The grant filter uses `readers`**, not the task's `group_ids`, `visible_roles` and `owner_id`. MITA-61 replaced the last two with the reader list, and `group_ids` now serves only the group filter.
- **Only the indexes the person may use are asked.** `users` is left out for everyone but Owners, and `secrets` for people who manage none. The grant filter is still added to every index that is asked.
- **Nothing about a search is stored**: no row, no audit event, and no setting to turn that on. Searches on the Audit page stay audited as before.
- **Marked text comes back as pieces** (`{text, match}`), as in the knowledge base list, never as HTML.
- **A search with several words also finds items that hold only some of them**, ranked lower. This is Meilisearch's default.
- **The route answers a type and an ID, not a link.** The frontend knows its own pages.
- **No rate limit.** Only signed-in people reach the route, and each request is small and capped.

## Verified facts

**In the code**

- `backend/app/search/readers.py`: `tokens_of(access)` already gives what a person counts as, written for this task.
- `backend/tests/indexer/test_readers_match_pages.py`: for seven kinds of people, the reader lists match exactly what the pages open. Its data can be reused here.
- `backend/app/search/indexes.py`: `type`, `readers`, `group_ids` and `updated_at` can be filtered today, tags cannot. Raising an index's `version` makes the indexer rebuild it at its next start.
- `backend/app/indexer/documents.py`: `INDEX_OF` maps each type to its index. Only servers and knowledge base entries carry tags.
- `backend/app/inventory/server_schemas.py`: `TAG_PATTERN` allows only lower-case letters, digits, dots, dashes and underscores. Entries use the same pattern.
- `backend/docker-entrypoint.sh`, `core/config.py`: the backend already gets `MEILI_URL` and the search-only `MEILI_KEY`. No route uses them yet.
- `backend/app/core/routes.py`: `NoInputRoute` keeps a refused value out of a 422 answer.
- `backend/Dockerfile` starts Uvicorn with its access log on. `caddy/Caddyfile` sets up no access log.

**From Meilisearch's documentation, not tried here**

- In a federated search, paging belongs to the `federation` object. A query that carries its own [is refused](https://www.meilisearch.com/docs/reference/errors), and so is one with its own facets.
- A weight [multiplies the ranking score](https://www.meilisearch.com/docs/reference/api/multi_search) of a query's results.
- One failing query fails the whole request.

**To prove in the first build step**, against the pinned Meilisearch v1.60.2, because the documentation doesn't say:

- Federated results carry the marked text.
- Counts per type respect the filter.
- How far paging reaches. I expect 1,000 results.

Two log facts also need proof by test: that Uvicorn writes the full address, and that Caddy writes it when it can't reach the backend.

## Architecture

```
browser ─ GET /api/search?q=… ─▶ router ─▶ query.py ─ one federated search ─▶ meilisearch
                                              ▲
                     grant filter from the person's current rights (PostgreSQL)
```

**New units**

| Unit | Purpose |
|---|---|
| `app/search/query.py` | Pure. Turns a person's rights, text and narrowing filters into the Meilisearch request. The only place that builds a search filter. |
| `app/search/results.py` | Pure. Turns Meilisearch's answer into results. Returns only the fields listed below. |
| `app/search/router.py`, `schemas.py` | The route and its models. |
| `app/core/access_log.py` | Replaces the value of `q` with `[hidden]` in the access log. |

**Changed**

- `app/search/client.py`: a `multi_search` call.
- `app/search/readers.py`: `indexes_of(access)`, the indexes a person may use.
- `app/search/indexes.py`: each index gets a weight. `servers` and `kb` allow filtering by `tags`, and their version goes to 2. `INDEX_OF` moves here, so the backend doesn't import the indexer.
- `app/main.py`: includes the router and installs the log filter.
- `caddy/Caddyfile`: hides `q` in Caddy's own log lines, such as the error when the backend is down.
- `README.md` and `AGENTS.md`.

There is no migration.

## Data and interfaces

### Request

`GET /api/search`, for any signed-in person.

| Parameter | Rule |
|---|---|
| `q` | Required, 1 to 200 characters after trimming |
| `type` | Optional, may repeat; one of the nine types |
| `group` | Optional server group ID |
| `tag` | Optional, must match `TAG_PATTERN` |
| `since`, `until` | Optional times, compared with `updated_at`; `until` is not included |
| `page`, `limit` | From 1; 20 per page by default, 50 at most, and no further than result 1,000 |

### Building the search

1. Read the person's rights from PostgreSQL, so a changed role applies to the next search. Then give the database connection back before asking Meilisearch.
2. Pick the indexes: those the person may use, cut by `type`, and by `tag` to `servers` and `kb`. If none is left, answer an empty list without asking.
3. Give each query the filter as a list, whose parts must all hold: the grant filter first, then each narrowing filter.
4. Put the person's text only in `q`.

### Answer

```json
{
  "items": [
    {
      "type": "kb_entry",
      "id": "…",
      "title": [{"text": "Disk full on ", "match": false}, {"text": "web-01", "match": true}],
      "excerpt": {"field": "body", "pieces": [{"text": "…", "match": false}]},
      "details": {"kind": "runbook", "tags": ["disk"], "servers": ["web-01"]},
      "updated_at": "2027-01-01T10:00:00Z"
    }
  ],
  "total": 1,
  "counts": {"kb_entry": 1},
  "page": 1,
  "limit": 20
}
```

- `excerpt` is the first searched field besides the title that holds a match, cut to about 240 characters. It is `null` when only the title matches.
- `counts` covers every match of the current filters, not only this page.
- `details` holds only these fields:

| Type | Details |
|---|---|
| `server` | address, os, role, group, tags |
| `server_group` | description |
| `kb_entry` | kind, tags, servers |
| `agent_session` | person, servers |
| `remote_session` | person, servers, account |
| `proposal` | state, servers |
| `secret` | kind, env_var |
| `user` | email, role, disabled |
| `audit_event` | actor, action, result |

`readers` and `group_ids` are never returned.

## Error handling and edge cases

- **Meilisearch is down, slow (over 3 seconds), refuses the key or lacks an index**: 503 `search_unavailable`. The log gets Meilisearch's error code, never the text or its message. The rest of the app keeps working.
- **Right after the upgrade**, a tag filter answers 503 until the indexer has rebuilt the two indexes. Searches without a tag keep working.
- **A group the person doesn't see, or that doesn't exist**: narrowing by it never adds a result and gives no error, so the answer doesn't tell the two apart.
- **A group filter leaves out items without a group**, such as agent sessions, users and platform entries.
- **Filter syntax in the text**, such as `" OR readers = "owner`, is searched as plain words.
- **Text that looks like a mark**: the marks Meilisearch puts around a match are random for each request, so a document can't fake one.
- **A 422** never repeats what was sent.

## Testing

Tests are written first, as `AGENTS.md` asks.

- **Pure units**: the grant filter is in every query for every kind of person; the text appears only in `q`; each narrowing filter; `indexes_of`; turning marked text into pieces; only the listed details come out.
- **Every role, in the security suites** (`tests/security/test_search_access.py`, real Meilisearch). An Owner, an Auditor, an Admin, an Admin without Manage secrets, an Operator, a person with two groups and one with none each search for every item of every type. They find exactly the items their pages open. This is the task's "done when".
- **Nothing widens the filter**: filter syntax in the text, and every narrowing filter, only ever return a subset of what the person could find anyway.
- **Rights change**: after a role is removed, the next search no longer finds that group's items.
- **Ranking**: with many audit events naming a server, the server and its entry still come first.
- **Paging, counts and errors**: including Meilisearch down, slow and without an index.
- **Logs**: the access log of a search, an Audit search and a knowledge base search holds `q=[hidden]` and not the text. In the stack checks, a searched word is in no container's log, also when the backend is down.
- **Existing suites**: the route joins the permission-coverage list with its reason, and the canary suite also searches and checks the answers.
- **Stack**: a server created through Caddy is found with `/api/search`.

## Risks

- **An unproven Meilisearch fact is wrong.** The first build step would show it. If federated results can't carry marked text, the backend marks the matches itself, as the knowledge base list does.
- **The weight 0.5 is a judgement.** Audit events still on top, or never seen, would show it. Changing it is one line and needs no rebuild.
- **A few seconds of lag**: a server just moved to another group can still be found by its old group until the indexer has caught up. MITA-61 accepted this. Opening the item still goes through its page's own check.
- **A proxy in front of Caddy may log full addresses itself.** We can't change that from here, and the README will say so.
- **Caddy's log filter** is the least certain part. The stack check with the backend down shows whether it works.

## Deferred

- **Counts for types that are filtered out**: reopens if MITA-63 wants a number beside each unselected type.
- **Playbooks, jobs and reports**: Phase 7 adds each to its index. The route needs only its type, its details and, if wanted, a weight.
- **Weights for other types**: reopens if another type crowds the list.
- **A rate limit**: reopens if searches slow Meilisearch down.

## Out of scope

- The header search box, the `Ctrl+K` palette, the `/search` page and links from results (MITA-63).
- Agents' `kb_search` and the searches of the Audit and knowledge base pages, apart from hiding their text in the logs.
- Audit events older than 90 days, which stay with the Audit page.
- Any change to who may find what.
