"""The indexes of Meilisearch and their settings, against the pinned image."""

import pytest

from app.search.client import Meili
from app.search.indexes import INDEXES, next_name

NAMES = ["servers", "kb", "sessions", "approvals", "secrets", "users", "audit"]


def test_there_are_exactly_seven_indexes():
    assert sorted(INDEXES) == sorted(NAMES)
    assert all(index.name == name for name, index in INDEXES.items())


def test_the_index_built_beside_a_live_one_has_its_own_name():
    assert next_name("servers") == "servers_next"
    assert not {next_name(name) for name in INDEXES} & set(INDEXES)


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
