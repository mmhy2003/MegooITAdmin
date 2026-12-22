"""The redaction of an entry's write: one vault door call against the group's secrets (or the whole vault's for a
platform entry), then the secret scan, which refuses a person's save and masks an agent's."""

import pytest
from auth_helpers import make_group, make_server
from conftest import owner_session
from executor_helpers import stored_secret
from fastapi import HTTPException
from sqlalchemy import text
from vault_door_helpers import refusing_door

from app.kb.redaction import Place, SecretLike, clean
from app.vault.door import use_door

GROUP_KEY = "group-wide-value"
PLATFORM_KEY = "platform-wide-value"
ELSEWHERE_KEY = "elsewhere-only-value"
TOKEN = "ghp_" + "a1B2c3D4e5" * 3 + "f6G7h8"  # 36 characters after the prefix


@pytest.fixture
async def group(vault_door):
    """A group with its own secret GROUP_KEY and a server allowed the platform secret PLATFORM_KEY; another group's
    secret ELSEWHERE_KEY is allowed only on that group's server. No opening is left from an earlier test."""
    async with owner_session() as session:
        await session.execute(text("DELETE FROM vault_openings"))
        await session.commit()
    group = await make_group("kb redactions")
    server = await make_server(group.id, "kb-redact-1")
    elsewhere = await make_group("kb elsewhere")
    elsewhere_server = await make_server(elsewhere.id, "kb-elsewhere-1")
    await stored_secret("GROUP_KEY", GROUP_KEY.encode(), group_id=group.id)
    await stored_secret("PLATFORM_KEY", PLATFORM_KEY.encode(), server_id=server.id)
    await stored_secret("ELSEWHERE_KEY", ELSEWHERE_KEY.encode(), server_id=elsewhere_server.id, group_id=elsewhere.id)
    return group.id


async def opening_rows() -> list[tuple]:
    async with owner_session() as session:
        rows = await session.execute(
            text("SELECT kind, target_id FROM vault_openings WHERE kind IN ('group-redaction', 'vault-redaction')")
        )
        return [tuple(row) for row in rows]


async def test_a_group_write_is_redacted_with_the_groups_secrets(group):
    body = f"group {GROUP_KEY}\nplatform {PLATFORM_KEY}\n"

    cleaned = await clean(group, "Title", body, ["db"], mask=False)

    assert cleaned.title == "Title"
    assert cleaned.body == "group [REDACTED:GROUP_KEY]\nplatform [REDACTED:PLATFORM_KEY]\n"
    assert cleaned.tags == ["db"]
    assert (cleaned.redacted, cleaned.masked) == (2, 0)
    assert cleaned.markers == ["GROUP_KEY", "PLATFORM_KEY"]
    assert await opening_rows() == [("group-redaction", group)]


async def test_another_groups_secret_is_left_as_typed(group):
    # The risk the design accepts: a group's write is redacted against its own group's secrets only.
    cleaned = await clean(group, "Title", f"elsewhere {ELSEWHERE_KEY}", [], mask=False)

    assert cleaned.body == f"elsewhere {ELSEWHERE_KEY}"
    assert (cleaned.redacted, cleaned.markers) == (0, [])


async def test_a_platform_write_is_redacted_with_every_secret(group):
    body = f"{GROUP_KEY} {PLATFORM_KEY} {ELSEWHERE_KEY}"

    cleaned = await clean(None, f"About {ELSEWHERE_KEY}", body, [], mask=False)

    assert cleaned.title == "About [REDACTED:ELSEWHERE_KEY]"
    assert cleaned.body == "[REDACTED:GROUP_KEY] [REDACTED:PLATFORM_KEY] [REDACTED:ELSEWHERE_KEY]"
    assert cleaned.redacted == 4
    assert cleaned.markers == ["ELSEWHERE_KEY", "GROUP_KEY", "PLATFORM_KEY"]
    assert await opening_rows() == [("vault-redaction", None)]


async def test_a_persons_secret_like_text_is_refused_with_places_in_the_redacted_text(group):
    title = "Reset password=hunter2hunter2"
    body = f"The key {GROUP_KEY} was rotated.\nThen {TOKEN} was used."

    with pytest.raises(SecretLike) as raised:
        await clean(group, title, body, [], mask=False)

    refused = raised.value
    assert refused.title == title
    assert refused.body == f"The key [REDACTED:GROUP_KEY] was rotated.\nThen {TOKEN} was used."
    assert [(p.field, p.kind) for p in refused.places] == [("title", "assignment"), ("body", "token")]
    texts = {"title": refused.title, "body": refused.body}
    assert [texts[p.field][p.start:p.end] for p in refused.places] == ["hunter2hunter2", TOKEN]
    assert all(isinstance(p, Place) for p in refused.places)


async def test_redaction_runs_before_the_scan(group):
    cleaned = await clean(group, "Title", f"password={GROUP_KEY}", [], mask=False)

    assert cleaned.body == "password=[REDACTED:GROUP_KEY]"
    assert (cleaned.redacted, cleaned.masked) == (1, 0)


async def test_an_agents_secret_like_text_is_masked(group):
    title = "Reset password=hunter2hunter2"
    body = f"{TOKEN} and {GROUP_KEY} and token: abcdefgh12345678"

    cleaned = await clean(group, title, body, [], mask=True)

    assert cleaned.title == "Reset password=[SECRET-LIKE]"
    assert cleaned.body == "[SECRET-LIKE] and [REDACTED:GROUP_KEY] and token: [SECRET-LIKE]"
    assert (cleaned.redacted, cleaned.masked) == (1, 3)
    assert cleaned.markers == ["GROUP_KEY"]


@pytest.mark.parametrize("mask", [False, True])
@pytest.mark.parametrize("tag", [GROUP_KEY, "token=abcdefgh12345678", TOKEN])
async def test_a_tag_holding_a_vault_value_or_secret_like_text_is_refused(group, tag, mask):
    with pytest.raises(HTTPException) as raised:
        await clean(group, "Title", "Body", ["db", tag], mask=mask)

    assert (raised.value.status_code, raised.value.detail) == (422, "secret_in_tags")


async def test_a_door_that_does_not_answer_refuses_with_503(group):
    use_door(refusing_door())
    try:
        with pytest.raises(HTTPException) as raised:
            await clean(group, "Title", "Body", [], mask=False)
    finally:
        use_door(None)

    assert (raised.value.status_code, raised.value.detail) == (503, "redaction_unavailable")


async def test_markers_already_in_the_text_are_not_counted_as_written(group):
    cleaned = await clean(group, "Title", "Old [REDACTED:OLD] stays", [], mask=False)

    assert cleaned.body == "Old [REDACTED:OLD] stays"
    assert (cleaned.redacted, cleaned.markers) == (0, [])


@pytest.mark.parametrize(
    ("title", "body"),
    [
        ("x" * (200 - len(GROUP_KEY)) + GROUP_KEY, "Body"),
        ("Title", "x" * (65536 - len(GROUP_KEY)) + GROUP_KEY),
    ],
    ids=["title", "body"],
)
async def test_a_write_its_markers_take_over_the_limit_is_refused(group, title, body):
    # [REDACTED:GROUP_KEY] is longer than the value it replaces: the text was within the limit as typed, not as stored.
    with pytest.raises(HTTPException) as raised:
        await clean(group, title, body, [], mask=False)

    assert (raised.value.status_code, raised.value.detail) == (422, "too_long")
