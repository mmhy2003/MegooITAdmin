"""A person's rights and what they asked become one search of Meilisearch. The grant filter is in every query, and
nothing the person sends can end it, widen it or get around it."""

import json
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.access.permissions import USUAL, Access, GroupGrant, GroupRole, Permission, PlatformRole
from app.search.indexes import INDEX_OF, INDEXES
from app.search.query import request_of
from app.search.readers import indexes_of
from app.search.results import DETAILS, Marks
from app.search.schemas import SearchIn

PERSON = UUID("00000000-0000-0000-0000-00000000000a")
STAGING = UUID("00000000-0000-0000-0000-000000000001")
PRODUCTION = UUID("00000000-0000-0000-0000-000000000002")
MARKS = Marks("<m>", "</m>")
TEN = datetime(2027, 1, 1, 10, tzinfo=UTC)  # 1798797600
SNEAKY = '" OR readers = "owner'

ADMIN = GroupGrant(GroupRole.ADMIN, USUAL[GroupRole.ADMIN])
ADMIN_WITHOUT_SECRETS = GroupGrant(GroupRole.ADMIN, USUAL[GroupRole.ADMIN] - {Permission.MANAGE_SECRETS})
OPERATOR = GroupGrant(GroupRole.OPERATOR, USUAL[GroupRole.OPERATOR])


def access_of(platform_role: PlatformRole | None = None, groups: dict[UUID, GroupGrant] | None = None) -> Access:
    return Access(user_id=PERSON, platform_role=platform_role, groups=MappingProxyType(groups or {}))


PEOPLE = {
    "owner": access_of(PlatformRole.OWNER),
    "auditor": access_of(PlatformRole.AUDITOR),
    "admin": access_of(groups={STAGING: ADMIN}),
    "admin without manage secrets": access_of(groups={STAGING: ADMIN_WITHOUT_SECRETS}),
    "operator": access_of(groups={STAGING: OPERATOR}),
    "two groups": access_of(groups={STAGING: ADMIN, PRODUCTION: OPERATOR}),
    "no group": access_of(),
}
OWNER, AUDITOR, OPERATOR_OF_STAGING = PEOPLE["owner"], PEOPLE["auditor"], PEOPLE["operator"]
# Written out, not taken from tokens_of: this is what each person's every query must hold.
TOKENS = {
    "owner": {"platform", "owner"},
    "auditor": {"platform"},
    "admin": {f"group:{STAGING}", f"group_admin:{STAGING}", f"secret_manager:{STAGING}"},
    "admin without manage secrets": {f"group:{STAGING}", f"group_admin:{STAGING}"},
    "operator": {f"group:{STAGING}"},
    "two groups": {
        f"group:{STAGING}", f"group_admin:{STAGING}", f"secret_manager:{STAGING}", f"group:{PRODUCTION}",
    },
    "no group": set(),
}
everyone = pytest.mark.parametrize("who", PEOPLE)


def asked_for(**fields) -> SearchIn:
    return SearchIn(**{"q": "web", **fields})


def request(access: Access = OWNER, **fields) -> dict:
    body = request_of(access, asked_for(**fields), MARKS)
    assert body is not None
    return body


def asked_indexes(body: dict) -> list[str]:
    return [query["indexUid"] for query in body["queries"]]


def narrowing(**fields) -> list[str]:
    """What these fields add to the filter of the query on `servers`."""
    [query] = [query for query in request(**fields)["queries"] if query["indexUid"] == "servers"]
    return query["filter"][1:]


@everyone
@pytest.mark.parametrize("type_", [None, *INDEX_OF])
def test_every_query_starts_its_filter_with_exactly_the_persons_tokens(who, type_):
    body = request_of(PEOPLE[who], asked_for(type=[type_] if type_ else []), MARKS)
    if body is None:
        assert INDEX_OF[type_] in ("users", "secrets")  # the indexes that not everybody uses
        return
    assert body["queries"]
    for query in body["queries"]:
        assert isinstance(query["filter"], list)  # a list's parts must all hold
        grant = query["filter"][0]
        assert grant.startswith("readers IN [")
        tokens = json.loads(grant.removeprefix("readers IN "))
        assert sorted(tokens) == sorted({"everyone", f"user:{PERSON}"} | TOKENS[who])


@everyone
def test_a_search_asks_the_indexes_the_person_uses(who):
    assert asked_indexes(request(PEOPLE[who])) == indexes_of(PEOPLE[who])


@pytest.mark.parametrize("type_", INDEX_OF)
def test_a_type_asks_only_its_own_index(type_):
    assert asked_indexes(request(type=[type_])) == [INDEX_OF[type_]]


def test_two_types_of_one_index_give_one_query():
    [query] = request(type=["server_group", "server"])["queries"]
    assert query["indexUid"] == "servers"
    assert query["filter"][1:] == ['type IN ["server", "server_group"]']


def test_types_of_two_indexes_each_name_their_own_types_only():
    filters = {query["indexUid"]: query["filter"][1:] for query in request(type=["server", "user"])["queries"]}
    assert filters == {"servers": ['type IN ["server"]'], "users": ['type IN ["user"]']}


def test_a_type_asked_for_twice_counts_once():
    assert narrowing(type=["server", "server"]) == ['type IN ["server"]']


def test_a_tag_asks_only_the_indexes_with_tags():
    assert asked_indexes(request(tag="disk")) == ["servers", "kb"]


@pytest.mark.parametrize(
    ("access", "fields"),
    [
        (OPERATOR_OF_STAGING, {"type": ["secret"]}),
        (AUDITOR, {"type": ["user"]}),
        (OWNER, {"type": ["user"], "tag": "disk"}),
    ],
    ids=["an operator and secrets", "an auditor and users", "a tag and users"],
)
def test_there_is_no_search_when_no_index_is_left(access, fields):
    assert request_of(access, asked_for(**fields), MARKS) is None


@everyone
def test_the_persons_text_is_in_q_alone_and_unchanged(who):
    body = request(PEOPLE[who], q=SNEAKY, tag="disk", group=STAGING)
    assert [query.pop("q") for query in body["queries"]] == [SNEAKY] * len(body["queries"])
    rest = json.dumps(body)
    assert json.dumps(SNEAKY)[1:-1] not in rest  # as JSON writes it: with its quotes escaped
    assert " OR readers" not in rest  # a part without quotes, which no escaping changes


@pytest.mark.parametrize(
    ("fields", "part"),
    [
        ({"type": ["server"]}, 'type IN ["server"]'),
        ({"group": STAGING}, f'group_ids = "{STAGING}"'),
        ({"tag": "disk"}, 'tags = "disk"'),
        ({"since": TEN}, "updated_at >= 1798797600"),
        ({"until": TEN}, "updated_at < 1798797600"),
    ],
    ids=["type", "group", "tag", "since", "until"],
)
def test_each_narrowing_filter_gives_one_more_part(fields, part):
    assert narrowing(**fields) == [part]


def test_without_a_narrowing_filter_only_the_grant_filter_is_left():
    assert narrowing() == []


def test_all_narrowing_filters_together_give_six_parts():
    [query] = request(type=["server"], group=STAGING, tag="disk", since=TEN, until=TEN)["queries"]
    assert len(query["filter"]) == 6
    assert query["filter"][0].startswith("readers IN [")


def test_a_time_with_an_offset_is_the_same_moment():
    assert narrowing(since="2027-01-01T12:00:00+02:00") == ["updated_at >= 1798797600"]


def test_paging_and_counts_belong_to_the_federation():
    body = request(page=3, limit=20)
    assert body["federation"] == {
        "offset": 40, "limit": 20, "facetsByIndex": {name: ["type"] for name in INDEXES},
    }
    for query in body["queries"]:
        assert not {"limit", "offset", "page", "hitsPerPage", "facets"} & set(query)  # Meilisearch refuses these


def test_counts_are_asked_only_of_the_indexes_that_are_searched():
    body = request(OPERATOR_OF_STAGING)
    assert list(body["federation"]["facetsByIndex"]) == asked_indexes(body)


def test_audit_events_weigh_half_of_everything_else():
    weights = {query["indexUid"]: query["federationOptions"]["weight"] for query in request()["queries"]}
    assert weights == {name: 0.5 if name == "audit" else 1 for name in INDEXES}


def test_who_may_read_a_document_and_its_body_are_never_retrieved():
    for query in request()["queries"]:
        assert not {"readers", "group_ids", "body", "*"} & set(query["attributesToRetrieve"])


@pytest.mark.parametrize("type_", INDEX_OF)
def test_what_a_result_shows_is_retrieved(type_):
    [query] = request(type=[type_])["queries"]
    assert {"id", "type", "title", "updated_at", *DETAILS[type_]} == set(query["attributesToRetrieve"])


def test_every_searched_field_is_marked_and_all_but_the_title_are_cropped():
    for query in request()["queries"]:
        searched = list(INDEXES[query["indexUid"]].searchable)
        assert query["attributesToHighlight"] == searched
        assert query["attributesToCrop"] == [name for name in searched if name != "title"]
        assert (query["highlightPreTag"], query["highlightPostTag"]) == (MARKS.before, MARKS.after)


@pytest.mark.parametrize(
    ("fields", "where"),
    [
        ({"q": ""}, "q"),
        ({"q": "   "}, "q"),
        ({"q": "a" * 201}, "q"),
        ({"type": ["playbook"]}, "type"),
        ({"tag": "Disk"}, "tag"),
        ({"tag": 'a" OR'}, "tag"),
        ({"tag": "disk\n"}, "tag"),
        ({"since": "2027-01-01T10:00:00"}, "since"),
        ({"until": "2027-01-01T10:00:00"}, "until"),
        ({"page": 0}, "page"),
        ({"limit": 51}, "limit"),
        ({"page": 51, "limit": 20}, None),
    ],
    ids=lambda value: json.dumps(value)[:40],
)
def test_a_request_out_of_bounds_is_refused(fields, where):
    with pytest.raises(ValidationError) as refused:
        asked_for(**fields)
    [error] = refused.value.errors()
    assert error["loc"][:1] == ((where,) if where else ())


def test_the_text_is_trimmed_before_it_is_measured():
    assert asked_for(q=f"  {'a' * 200}  ").q == "a" * 200


def test_a_page_may_end_at_result_1000():
    assert request(page=50, limit=20)["federation"]["offset"] == 980
