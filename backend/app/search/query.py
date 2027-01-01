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
