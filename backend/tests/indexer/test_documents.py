"""The documents the indexer builds: what each type holds and who may find it, that no text leaves unredacted, and the
pages and counts a rebuild uses. Everything is read as the indexer's role, so a missing grant fails here."""

import logging
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from approvals_helpers import as_role
from auth_helpers import add_grant, make_group, make_server, make_user
from executor_helpers import stored_secret
from vault_door_helpers import INDEXER_TOKEN, caller_door, refusing_door, vault_app
from vault_helpers import make_secret

from app.indexer import documents
from app.indexer.documents import Draft
from app.kb.schemas import MAX_BODY
from app.vault.crypto import VaultError
from app.vault.door import use_door

NOW = datetime(2026, 12, 31, 9, 30, tzinfo=UTC)
WHEN = datetime(2026, 12, 30, 8, 0, tzinfo=UTC)
VALUE = "Tr0ub4dor-and-3-horses"
TOKEN = "ghp_" + "a1B2" * 9


@pytest.fixture
async def read(clean_search, vault_door, executor_sessions, indexer_sessions):
    """Reads as the indexer does: its own role, and its own token at the vault door."""
    use_door(caller_door(vault_app(executor_sessions), INDEXER_TOKEN))  # vault_door puts the settings' door back
    async with indexer_sessions() as db:
        yield db


async def dated(table: str, column: str, item_id: UUID) -> None:
    await as_role(f"UPDATE {table} SET {column} = :at WHERE id = :id", {"at": WHEN, "id": item_id})


async def document(db, entity: str, item_id: UUID) -> dict:
    drafts = await documents.build(db, entity, [str(item_id)], NOW)
    assert list(drafts) == [str(item_id)]
    [found] = await documents.finished(list(drafts.values()))
    return found


def made(**over) -> Draft:
    values = {"id": "7", "type": "server", "readers": ["platform"], "updated_at": WHEN, "texts": {"title": "web-01"}}
    return Draft(**(values | over))


async def test_a_server(read):
    group = await make_group("Web")
    server = await make_server(group.id, "web-01", address="10.1.2.3", role="proxy", tags=("nginx", "blue"))
    await dated("servers", "updated_at", server.id)

    assert await document(read, "server", server.id) == {
        "id": str(server.id),
        "type": "server",
        "title": "web-01",
        "address": "10.1.2.3",
        "os": "linux",
        "role": "proxy",
        "group": "Web",
        "tags": ["blue", "nginx"],
        "readers": ["platform", f"group:{group.id}"],
        "group_ids": [str(group.id)],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_server_without_a_role_or_tags(read):
    group = await make_group("Web")
    server = await make_server(group.id, "win-01", os="windows")

    found = await document(read, "server", server.id)

    assert (found["os"], found["role"], found["tags"]) == ("windows", "", [])


async def test_each_server_keeps_its_own_tags_and_group(read):
    web, databases = await make_group("Web"), await make_group("Databases")
    one = await make_server(web.id, "web-01", tags=("nginx",))
    two = await make_server(databases.id, "db-01", tags=("postgres",))

    drafts = await documents.build(read, "server", [str(one.id), str(two.id)], NOW)

    assert {i: (d.texts["tags"], d.texts["group"], d.group_ids) for i, d in drafts.items()} == {
        str(one.id): (["nginx"], "Web", [str(web.id)]),
        str(two.id): (["postgres"], "Databases", [str(databases.id)]),
    }


async def test_a_server_group(read):
    group = await make_group("Web", "Front ends")
    await dated("server_groups", "created_at", group.id)

    assert await document(read, "server_group", group.id) == {
        "id": str(group.id),
        "type": "server_group",
        "title": "Web",
        "description": "Front ends",
        "readers": ["platform", f"group:{group.id}"],
        "group_ids": [str(group.id)],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_group_without_a_description(read):
    group = await make_group("Web")

    assert (await document(read, "server_group", group.id))["description"] == ""


async def test_a_person_with_group_roles(read):
    """Each role once, however many groups it is held in."""
    user, _ = await make_user(email="ann@example.com", name="Ann", enrolled=False, platform_role=None)
    for name, role in (("Web", "operator"), ("Databases", "admin"), ("Mail", "operator")):
        await add_grant(user.id, (await make_group(name)).id, role)
    await dated("users", "created_at", user.id)

    assert await document(read, "user", user.id) == {
        "id": str(user.id),
        "type": "user",
        "title": "Ann",
        "email": "ann@example.com",
        "role": ["admin", "operator"],
        "disabled": False,
        "readers": ["owner"],
        "group_ids": [],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_disabled_auditor_and_a_person_without_a_role(read):
    auditor, _ = await make_user(email="eve@example.com", enrolled=False, platform_role="auditor", disabled=True)
    nobody, _ = await make_user(email="bob@example.com", enrolled=False, platform_role=None)

    first, second = await document(read, "user", auditor.id), await document(read, "user", nobody.id)

    assert (first["role"], first["disabled"]) == (["auditor"], True)
    assert (second["role"], second["disabled"]) == ([], False)


async def test_a_group_secret(read):
    group = await make_group("Web")
    secret = await stored_secret("db-password", VALUE.encode(), group_id=group.id, env_var="DB_PASSWORD")
    await as_role("UPDATE secrets SET description = 'The main database' WHERE id = :id", {"id": secret})
    await dated("secrets", "updated_at", secret)

    assert await document(read, "secret", secret) == {
        "id": str(secret),
        "type": "secret",
        "title": "db-password",
        "description": "The main database",
        "env_var": "DB_PASSWORD",
        "kind": "password",
        "readers": ["owner", f"secret_manager:{group.id}"],
        "group_ids": [str(group.id)],
        "updated_at": int(WHEN.timestamp()),
    }


async def test_a_platform_secret_is_only_the_owners(read):
    secret = await stored_secret("root-token", VALUE.encode(), env_var=None)

    found = await document(read, "secret", secret)

    assert (found["readers"], found["group_ids"]) == (["owner"], [])
    assert (found["description"], found["env_var"], found["kind"]) == ("", "", "password")


async def test_a_deleted_item_has_no_document(read):
    group = await make_group("Web")
    kept, gone = await make_server(group.id, "web-01"), await make_server(group.id, "web-02")
    await as_role("DELETE FROM servers WHERE id = :id", {"id": gone.id})

    assert list(await documents.build(read, "server", [str(gone.id), str(kept.id)], NOW)) == [str(kept.id)]


@pytest.mark.parametrize("entity", ["server", "server_group", "secret", "user"])
async def test_an_id_nothing_has_gives_no_document(read, entity):
    assert await documents.build(read, entity, [str(uuid4())], NOW) == {}


async def test_pages_return_every_id_once(read):
    group = await make_group("Web")
    ids = {str((await make_server(group.id, f"web-{n}")).id) for n in range(5)}
    pages, after = [], None

    while page := await documents.page(read, "server", after, 2, NOW):
        pages.append(page)
        after = page[-1]

    assert [len(page) for page in pages] == [2, 2, 1]
    returned = [item for page in pages for item in page]
    assert len(returned) == 5 and set(returned) == ids


async def test_the_count_of_servers_adds_the_groups(read):
    web = await make_group("Web")
    await make_group("Empty")
    for name in ("web-01", "web-02", "web-03"):
        await make_server(web.id, name)
    await make_secret("db-password", web.id)
    await make_user(enrolled=False)

    counts = {index: await documents.count(read, index, NOW) for index in ("servers", "secrets", "users")}

    assert counts == {"servers": 5, "secrets": 1, "users": 1}


async def test_a_stored_secrets_value_is_redacted(read):
    """The secret is of a group the server is not in: every secret of the vault counts."""
    await stored_secret("DB_KEY", VALUE.encode(), group_id=(await make_group("Databases")).id)
    server = await make_server((await make_group("Web")).id, "web-01", role=f"proxy {VALUE}")

    assert (await document(read, "server", server.id))["role"] == "proxy [REDACTED:DB_KEY]"


async def test_secret_like_text_is_masked(read):
    group = await make_group("Web", f"Deploys with {TOKEN}")

    assert (await document(read, "server_group", group.id))["description"] == "Deploys with [SECRET-LIKE]"


async def test_redaction_leaves_ids_readers_and_fixed_words(read):
    """A secret whose value is an ID or a fixed word must not break who finds the document."""
    await stored_secret("ODD", b"3f0c2f8e-odd")
    draft = made(
        id="3f0c2f8e-odd", readers=["user:3f0c2f8e-odd"], group_ids=["3f0c2f8e-odd"],
        fixed={"state": "3f0c2f8e-odd"}, texts={"title": "3f0c2f8e-odd"},
    )

    assert await documents.finished([draft]) == [
        {
            "id": "3f0c2f8e-odd",
            "type": "server",
            "readers": ["user:3f0c2f8e-odd"],
            "group_ids": ["3f0c2f8e-odd"],
            "state": "3f0c2f8e-odd",
            "title": "[REDACTED:ODD]",
            "updated_at": int(WHEN.timestamp()),
        }
    ]


async def test_each_text_returns_to_its_own_field_and_document(read):
    drafts = [
        made(id="1", texts={"title": "one", "tags": ["a", "b"], "role": ""}),
        made(id="2", texts={"title": "two", "tags": [], "role": "proxy"}),
    ]

    assert [(d["title"], d["tags"], d["role"]) for d in await documents.finished(drafts)] == [
        ("one", ["a", "b"], ""),
        ("two", [], "proxy"),
    ]


async def test_a_title_is_one_line_of_at_most_200_characters(read):
    [found] = await documents.finished([made(texts={"title": "  df\n\t-h " + "x" * 300})])

    assert found["title"] == "df -h " + "x" * 194


async def test_a_value_across_the_titles_cut_leaves_no_part_of_itself(read):
    await stored_secret("DB_KEY", VALUE.encode())
    before = "x" * 190 + " "

    [found] = await documents.finished([made(texts={"title": before + VALUE})])

    assert found["title"] == before + "[REDACTED"
    assert VALUE[:4] not in found["title"]


async def test_a_text_too_long_to_redact_is_left_out(read, caplog):
    fits, too_long = "y" * MAX_BODY, "z" * (MAX_BODY + 1)

    with caplog.at_level(logging.WARNING, logger="app.indexer"):
        [found] = await documents.finished([made(texts={"title": "web-01", "role": too_long, "description": fits})])

    assert (found["title"], found["role"], found["description"]) == ("web-01", "", fits)
    [record] = [r for r in caplog.records if r.name == "app.indexer"]
    assert record.getMessage() == "Left out a text too long to redact: server 7, role"


async def test_nothing_is_finished_while_the_vault_door_is_down(read):
    use_door(refusing_door())

    with pytest.raises(VaultError):
        await documents.finished([made()])


async def test_no_drafts_ask_the_vault_door_nothing(read):
    use_door(refusing_door())

    assert await documents.finished([]) == []


@pytest.mark.parametrize(
    "now",
    [NOW, datetime(2026, 12, 31, tzinfo=UTC), datetime(2027, 1, 1, 1, 30, tzinfo=timezone(timedelta(hours=2)))],
)
def test_audit_events_count_from_midnight_utc_90_days_back(now):
    assert documents.audit_since(now) == datetime(2026, 10, 2, tzinfo=UTC)
