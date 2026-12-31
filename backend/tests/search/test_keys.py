"""The search key and the indexer key: their values, their rights and the command that prints a value."""

import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import pytest

from app.search.client import Meili
from app.search.indexes import INDEXES, next_name
from app.search.keys import INDEXER, KEYS, SEARCH, value

BACKEND = Path(__file__).resolve().parents[2]
MASTER_KEY = "m" * 32
# printf %s <the key's ID> | openssl dgst -sha256 -hmac mmmmmmmmmmmmmmmmmmmmmmmmmmmmmmmm
VALUES = {
    "search": "a35bf12600f7bbb9cb267a5fb4d5b36b2667f84d96880dd6b1779473d85f836c",
    "indexer": "477eeaa2cac15bb1fb79fd1ce97203d664aa58f679d407378fd22bab536c2b60",
}


def run(*arguments: str, master_key: str | None = MASTER_KEY) -> subprocess.CompletedProcess[str]:
    env = {name: held for name, held in os.environ.items() if name != "MEILI_MASTER_KEY"}
    if master_key is not None:
        env["MEILI_MASTER_KEY"] = master_key
    return subprocess.run(
        [sys.executable, "-m", "app.search.keys", *arguments],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60,
    )


@pytest.mark.parametrize("name", ["search", "indexer"])
def test_a_value_is_the_hmac_of_the_keys_id_under_the_master_key(name):
    assert value(MASTER_KEY, KEYS[name]) == VALUES[name]


def test_the_two_ids_are_version_4_uuids_and_differ():
    for key in (SEARCH, INDEXER):
        assert UUID(key.uid).version == 4
        assert str(UUID(key.uid)) == key.uid  # lowercase with hyphens, as Meilisearch hashes it
    assert SEARCH.uid != INDEXER.uid


def test_the_search_key_may_only_search_the_live_indexes():
    assert SEARCH.actions == ("search",)
    assert sorted(SEARCH.indexes) == sorted(INDEXES)


def test_the_indexer_key_may_not_manage_keys():
    assert not [action for action in INDEXER.actions if action == "*" or action.startswith("keys.")]


def test_the_indexer_key_names_the_live_indexes_and_those_built_beside_them():
    assert sorted(INDEXER.indexes) == sorted([*INDEXES, *map(next_name, INDEXES)])


@pytest.mark.parametrize("name", ["search", "indexer"])
def test_the_command_prints_the_value_alone(name):
    result = run(name)
    assert (result.returncode, result.stdout, result.stderr) == (0, VALUES[name] + "\n", "")


@pytest.mark.parametrize("master_key", [None, ""])
def test_the_command_without_a_master_key_says_so_and_exits_1(master_key):
    result = run("search", master_key=master_key)
    assert (result.returncode, result.stdout, result.stderr) == (1, "", "MEILI_MASTER_KEY is not set\n")


@pytest.mark.parametrize("arguments", [["master"], [], ["search", "indexer"]])
def test_the_command_with_another_name_shows_its_usage_and_exits_2(arguments):
    result = run(*arguments)
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr == "usage: python -m app.search.keys search|indexer\n"


@pytest.mark.parametrize("name", ["search", "indexer"])
async def test_meilisearch_takes_a_key_and_gives_it_the_value_worked_out(meili_master: Meili, name):
    key = KEYS[name]
    if await meili_master.key(key.uid) is not None:
        await meili_master.delete_key(key.uid)
    try:
        made = await meili_master.create_key(key.body())
        assert made["key"] == value(os.environ["TEST_MEILI_MASTER_KEY"], key)
        assert sorted(made["actions"]) == sorted(key.actions)
        assert sorted(made["indexes"]) == sorted(key.indexes)
        assert made["expiresAt"] is None
    finally:
        if await meili_master.key(key.uid) is not None:
            await meili_master.delete_key(key.uid)
