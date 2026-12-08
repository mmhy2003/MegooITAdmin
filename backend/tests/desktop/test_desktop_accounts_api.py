"""The desktop accounts an Owner, or the group's Admin, keeps on a server: add, list, change and remove, each change
an event of the server, and never a password in a response, an event or a row in clear."""

import pytest
from auth_helpers import add_grant, audit_rows, events, make_group, make_server, signed_in
from conftest import owner_session
from sqlalchemy import func, select
from vault_door_helpers import forget_master_key, open_column

from app.desktop.models import DesktopAccount
from app.vault.crypto import is_sealed_blob

OWNER = "owner@example.com"
ADMIN = "ada@example.com"
OPERATOR = "otto@example.com"
OUTSIDER = "olga@example.com"
CANARY = "Canary-Desk-Pass-7"


def url(server_id, account_id=None) -> str:
    base = f"/api/servers/{server_id}/desktop-accounts"
    return base if account_id is None else f"{base}/{account_id}"


async def stored(account_id) -> DesktopAccount:
    async with owner_session() as session:
        return (await session.scalars(select(DesktopAccount).where(DesktopAccount.id == account_id))).one()


async def count_of(server_id) -> int:
    async with owner_session() as session:
        query = select(func.count()).select_from(DesktopAccount).where(DesktopAccount.server_id == server_id)
        return await session.scalar(query)


@pytest.mark.parametrize("email, platform_role", [(OWNER, "owner"), (ADMIN, None)])
async def test_an_owner_and_the_groups_admin_add_list_change_and_remove(api, clock, email, platform_role):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, email, platform_role) as (user, client):
        if platform_role is None:
            await add_grant(user.id, staging.id, "admin")

        added = await client.post(
            url(server.id), json={"username": "Administrator", "domain": "CORP", "password": CANARY}
        )
        assert added.status_code == 201, added.text
        account = added.json()
        assert set(account) == {"id", "username", "domain", "label", "created_at", "updated_at"}
        assert (account["username"], account["domain"]) == ("Administrator", "CORP")
        assert account["label"] == "CORP\\Administrator"

        listed = await client.get(url(server.id))
        assert listed.status_code == 200, listed.text
        assert listed.json() == [account]

        changed = await client.patch(url(server.id, account["id"]), json={"domain": None})
        assert changed.status_code == 200, changed.text
        assert (changed.json()["domain"], changed.json()["label"]) == (None, "Administrator")

        removed = await client.delete(url(server.id, account["id"]))
        assert removed.status_code == 204, removed.text
        assert removed.content == b""
        assert (await client.get(url(server.id))).json() == []

    (added_event,) = await events("server.desktop_account_added")
    assert (added_event.actor_id, added_event.result, added_event.mfa) == (str(user.id), "success", True)
    assert (added_event.target_type, added_event.target_id, added_event.target_name) == (
        "server",
        str(server.id),
        "win-01",
    )
    assert added_event.context == {"server_group_id": str(staging.id)}
    assert added_event.result_detail == {"account_id": account["id"], "username": "Administrator", "domain": "CORP"}

    (changed_event,) = await events("server.desktop_account_changed")
    assert changed_event.change == {"domain": {"before": "CORP", "after": None}}
    assert changed_event.result_detail == {"account_id": account["id"], "username": "Administrator", "domain": None}

    (removed_event,) = await events("server.desktop_account_removed")
    assert removed_event.target_id == str(server.id)
    assert removed_event.result_detail == {"account_id": account["id"], "username": "Administrator", "domain": None}


async def test_an_operator_with_connect_desktop_gets_403_and_someone_outside_the_group_404(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        account = (await owner.post(url(server.id), json={"username": "desk", "password": CANARY})).json()

    async with signed_in(api, clock, OPERATOR) as (otto, operator):
        await add_grant(otto.id, staging.id, "operator", connect_rdp=True)
        async with signed_in(api, clock, OUTSIDER) as (olga, outsider):
            for client, status, detail in ((operator, 403, "forbidden"), (outsider, 404, "not_found")):
                for response in (
                    await client.get(url(server.id)),
                    await client.post(url(server.id), json={"username": "other", "password": CANARY}),
                    await client.patch(url(server.id, account["id"]), json={"username": "renamed"}),
                    await client.delete(url(server.id, account["id"])),
                ):
                    assert (response.status_code, response.json()) == (status, {"detail": detail})

    denied = await events("access.denied")
    assert [event.actor_id for event in denied] == [str(otto.id)] * 4 + [str(olga.id)] * 4
    assert await count_of(server.id) == 1
    assert (await stored(account["id"])).username == "desk"


async def test_the_ninth_account_is_refused(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        for n in range(8):
            response = await client.post(url(server.id), json={"username": f"user{n}", "password": CANARY})
            assert response.status_code == 201, response.text
        ninth = await client.post(url(server.id), json={"username": "user8", "password": CANARY})

    assert (ninth.status_code, ninth.json()) == (409, {"detail": "too_many_accounts"})
    assert await count_of(server.id) == 8
    assert len(await events("server.desktop_account_added")) == 8


async def test_the_same_name_in_another_case_is_refused(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        first = await client.post(url(server.id), json={"username": "Desk", "domain": "Corp", "password": CANARY})
        assert first.status_code == 201, first.text
        again = await client.post(url(server.id), json={"username": "DESK", "domain": "corp", "password": "other"})
        other = await client.post(url(server.id), json={"username": "second", "password": CANARY})
        renamed = await client.patch(url(server.id, other.json()["id"]), json={"username": "desk", "domain": "CORP"})

    assert (again.status_code, again.json()) == (409, {"detail": "account_exists"})
    assert (renamed.status_code, renamed.json()) == (409, {"detail": "account_exists"})
    assert await count_of(server.id) == 2
    assert len(await events("server.desktop_account_added")) == 2
    assert await events("server.desktop_account_changed") == []


async def test_a_windows_account_needs_a_user_name_and_a_vnc_password_does_not(api, clock):
    staging = await make_group("staging")
    windows = await make_server(staging.id, "win-01", os="windows", port=3389)
    linux = await make_server(staging.id, "lin-01")
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        refused = await client.post(url(windows.id), json={"password": CANARY})
        vnc = await client.post(url(linux.id), json={"username": None, "password": CANARY})
        desk = await client.post(url(windows.id), json={"username": "desk", "password": CANARY})
        cleared = await client.patch(url(windows.id, desk.json()["id"]), json={"username": None})

    assert (refused.status_code, refused.json()) == (422, {"detail": "username_required"})
    assert (cleared.status_code, cleared.json()) == (422, {"detail": "username_required"})
    assert vnc.status_code == 201, vnc.text
    assert (vnc.json()["username"], vnc.json()["domain"], vnc.json()["label"]) == (None, None, "VNC password")


@pytest.mark.parametrize(
    "body",
    [
        {"username": "desk"},
        {"username": "desk", "password": ""},
        {"username": "desk", "password": "x" * 257},
        {"username": "desk", "password": CANARY + "x" * 257},
        {"username": "a\\b", "password": CANARY},
        {"username": "de\nsk", "password": CANARY},
        {"username": "x" * 105, "password": CANARY},
        {"username": "desk", "domain": "x" * 65, "password": CANARY},
        {"username": "desk", "domain": "CORP\\EU", "password": CANARY},
        {"username": "desk", "password": CANARY, "port": 3389},
    ],
)
async def test_a_malformed_account_is_refused(api, clock, body):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        response = await client.post(url(server.id), json=body)
    assert response.status_code == 422, response.text
    assert CANARY not in response.text
    assert await count_of(server.id) == 0


async def test_an_over_long_password_is_refused_without_echoing_it(api, clock):
    """pydantic puts what it refused in each error's input: the password must not come back in the 422."""
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        account_id = (await client.post(url(server.id), json={"username": "desk", "password": CANARY})).json()["id"]
        refused = [
            await client.post(url(server.id), json={"username": "spare", "password": CANARY + "x" * 257}),
            await client.patch(url(server.id, account_id), json={"password": CANARY + "x" * 257}),
        ]

    for response in refused:
        assert response.status_code == 422, response.text
        assert CANARY not in response.text
        (error,) = response.json()["detail"]
        assert error["loc"] == ["body", "password"]
        assert "input" not in error


async def test_the_password_is_in_no_response_no_event_and_no_row_in_clear(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        responses = [await client.post(url(server.id), json={"username": "desk", "password": CANARY})]
        account_id = responses[0].json()["id"]
        responses.append(await client.get(url(server.id)))
        responses.append(await client.patch(url(server.id, account_id), json={"password": CANARY + "!"}))
        responses.append(await client.patch(url(server.id, account_id), json={"password": CANARY}))

    for response in responses:
        assert response.status_code in (200, 201), response.text
        assert CANARY not in response.text
    assert not [row for row in await audit_rows() if CANARY in row]
    account = await stored(account_id)
    assert CANARY.encode() not in account.password
    assert open_column("desktop-password", account.id, account.password) == CANARY.encode()


async def test_a_saved_password_is_a_sealed_blob(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        added = (await client.post(url(server.id), json={"username": "desk", "password": CANARY})).json()
        first = (await stored(added["id"])).password
        changed = await client.patch(url(server.id, added["id"]), json={"password": CANARY})

    assert changed.status_code == 200, changed.text
    account = await stored(added["id"])
    assert is_sealed_blob(first) and is_sealed_blob(account.password)
    assert account.password != first
    assert open_column("desktop-password", account.id, account.password) == CANARY.encode()


async def test_saving_without_a_master_key_gives_503_vault_not_ready(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        added = (await client.post(url(server.id), json={"username": "desk", "password": "first"})).json()
        await forget_master_key()
        new = await client.post(url(server.id), json={"username": "other", "password": CANARY})
        changed = await client.patch(url(server.id, added["id"]), json={"password": CANARY})

    for response in (new, changed):
        assert (response.status_code, response.json()) == (503, {"detail": "vault_not_ready"})
    assert await count_of(server.id) == 1
    assert not await events("server.desktop_account_changed")
    assert open_column("desktop-password", added["id"], (await stored(added["id"])).password) == b"first"


async def test_a_password_change_shows_only_that_it_changed(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        added = (await client.post(url(server.id), json={"username": "desk", "password": "first"})).json()
        changed = await client.patch(url(server.id, added["id"]), json={"password": CANARY})
        same = await client.patch(url(server.id, added["id"]), json={"username": "desk", "domain": None})
        missing = await client.patch(url(server.id, "00000000-0000-0000-0000-000000000000"), json={"password": "x"})
        null = await client.patch(url(server.id, added["id"]), json={"password": None})

    assert changed.status_code == 200, changed.text
    (event,) = await events("server.desktop_account_changed")
    assert event.change == {"password": {"before": "set", "after": "changed"}}
    assert event.result_detail == {"account_id": added["id"], "username": "desk", "domain": None}
    account = await stored(added["id"])
    assert open_column("desktop-password", account.id, account.password) == CANARY.encode()
    assert account.updated_at > account.created_at
    assert changed.json()["updated_at"] != added["updated_at"]

    assert (same.status_code, same.json()) == (409, {"detail": "no_change"})
    assert (missing.status_code, missing.json()) == (404, {"detail": "not_found"})
    assert null.status_code == 422, null.text


async def test_an_account_of_another_server_is_not_found(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    other = await make_server(staging.id, "win-02", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        account = (await client.post(url(other.id), json={"username": "desk", "password": CANARY})).json()
        changed = await client.patch(url(server.id, account["id"]), json={"username": "renamed"})
        removed = await client.delete(url(server.id, account["id"]))

    assert (changed.status_code, changed.json()) == (404, {"detail": "not_found"})
    assert (removed.status_code, removed.json()) == (404, {"detail": "not_found"})
    assert (await stored(account["id"])).username == "desk"


async def test_deleting_the_server_deletes_its_accounts(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    async with signed_in(api, clock, OWNER, "owner") as (_, client):
        for name in ("desk", "admin"):
            response = await client.post(url(server.id), json={"username": name, "password": CANARY})
            assert response.status_code == 201, response.text
        assert (await client.delete(f"/api/servers/{server.id}")).status_code == 204

    assert await count_of(server.id) == 0
