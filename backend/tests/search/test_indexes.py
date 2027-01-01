"""The indexes of Meilisearch and their settings, against the pinned image."""

from dataclasses import replace

import pytest

from app.search.client import Meili
from app.search.indexes import INDEX_OF, INDEXES, next_name

NAMES = ["servers", "kb", "sessions", "approvals", "secrets", "users", "audit"]
TAGGED = {"servers", "kb"}


def test_there_are_exactly_seven_indexes():
    assert sorted(INDEXES) == sorted(NAMES)
    assert all(index.name == name for name, index in INDEXES.items())


def test_the_index_built_beside_a_live_one_has_its_own_name():
    assert next_name("servers") == "servers_next"
    assert not {next_name(name) for name in INDEXES} & set(INDEXES)


def test_every_type_of_document_has_an_index_and_every_index_a_type():
    assert set(INDEX_OF.values()) == set(INDEXES)


@pytest.mark.parametrize("name", NAMES)
def test_tags_filter_only_the_indexes_whose_documents_have_them(name):
    assert ("tags" in INDEXES[name].settings()["filterableAttributes"]) == (name in TAGGED)


@pytest.mark.parametrize("name", NAMES)
def test_an_index_that_got_the_tag_filter_is_rebuilt_and_the_others_are_not(name):
    assert INDEXES[name].version == (2 if name in TAGGED else 1)


@pytest.mark.parametrize("name", NAMES)
def test_audit_events_weigh_half_of_everything_else(name):
    assert INDEXES[name].weight == (0.5 if name == "audit" else 1)


@pytest.mark.parametrize("name", NAMES)
def test_the_weight_is_no_setting_so_changing_it_needs_no_rebuild(name):
    index = INDEXES[name]
    assert replace(index, weight=index.weight / 4).settings() == index.settings()


@pytest.mark.parametrize("name", NAMES)
def test_the_title_is_searched_first(name):
    assert INDEXES[name].settings()["searchableAttributes"][0] == "title"


@pytest.mark.parametrize("name", NAMES)
def test_the_readers_filter_a_search_and_are_never_searched(name):
    settings = INDEXES[name].settings()
    assert "readers" in settings["filterableAttributes"]
    assert "readers" not in settings["searchableAttributes"]
    assert "*" not in settings["searchableAttributes"]


@pytest.mark.parametrize("name", NAMES)
async def test_meilisearch_takes_the_settings_and_returns_them_unchanged(meili_master: Meili, name):
    settings = INDEXES[name].settings()
    await meili_master.wait(await meili_master.create_index(name))
    await meili_master.wait(await meili_master.set_settings(name, settings))
    stored = await meili_master._ask("GET", f"/indexes/{name}/settings")
    assert {setting: stored[setting] for setting in settings} == settings
