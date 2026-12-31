from uuid import uuid4

import pytest
import asyncssh
from auth_helpers import actions, add_grant, certificate_line, events, make_group, make_server, signed_in
from conftest import owner_session
from kb_helpers import monitored
from sqlalchemy import func, select, update

from app.core.db import SessionLocal
from app.inventory.models import Server
from app.kb import facts
from app.ssh import hostkeys

OWNER = "owner@example.com"
ADMIN = "ada@example.com"
OPERATOR = "otto@example.com"
EDIT_ACTIONS = ("server.changed", "server.moved", "server.tags_changed")


async def edit_events() -> list:
    """The edit events, in the order they were recorded."""
    found = [event for action in EDIT_ACTIONS for event in await events(action)]
    return sorted(found, key=lambda event: event.seq)


async def stored(server_id) -> Server:
    async with SessionLocal() as session:
        return await session.scalar(select(Server).where(Server.id == server_id))


async def test_changing_fields_records_server_changed(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01", tags=("web",))
    before = await stored(server.id)
    async with signed_in(api, clock, ADMIN) as (ada, client):
        await add_grant(ada.id, staging.id, "admin")
        response = await client.patch(f"/api/servers/{server.id}", json={"address": "10.0.0.2", "port": 2222})

    assert response.status_code == 200, response.text
    assert (response.json()["address"], response.json()["port"]) == ("10.0.0.2", 2222)
    assert response.json()["tags"] == ["web"]
    assert response.json()["updated_at"] > response.json()["created_at"]
    assert (await stored(server.id)).updated_at > before.updated_at

    (changed,) = await edit_events()
    assert (changed.action, changed.actor_id, changed.result, changed.mfa) == (
        "server.changed",
        str(ada.id),
        "success",
        True,
    )
    assert (changed.target_type, changed.target_id, changed.target_name) == ("server", str(server.id), "db-01")
    assert changed.context == {"server_group_id": str(staging.id)}
    assert changed.change == {
        "address": {"before": "10.0.0.1", "after": "10.0.0.2"},
        "port": {"before": 22, "after": 2222},
    }


TERMINAL_ACCOUNTS = {"connection_settings": {"username": "megoo", "terminal_accounts": ["ops"]}}


async def test_the_owner_sets_the_terminal_accounts(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(f"/api/servers/{server.id}", json=TERMINAL_ACCOUNTS)

    assert response.status_code == 200, response.text
    settings = {"username": "megoo", "terminal_accounts": ["ops"], "vnc_port": None, "command_account": None}
    assert response.json()["connection_settings"] == settings
    assert (await stored(server.id)).connection_settings["terminal_accounts"] == ["ops"]
    (changed,) = await edit_events()
    assert changed.action == "server.changed"
    assert list(changed.change) == ["connection_settings"]
    assert changed.change["connection_settings"]["after"]["terminal_accounts"] == ["ops"]


async def test_an_admin_of_the_group_sets_the_terminal_accounts_and_an_operator_cannot(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    async with (
        signed_in(api, clock, ADMIN) as (ada, admin),
        signed_in(api, clock, OPERATOR) as (otto, operator),
    ):
        await add_grant(ada.id, staging.id, "admin")
        await add_grant(otto.id, staging.id, "operator")
        refused = await operator.patch(f"/api/servers/{server.id}", json=TERMINAL_ACCOUNTS)
        assert (refused.status_code, refused.json()) == (403, {"detail": "forbidden"})
        assert await edit_events() == []

        response = await admin.patch(f"/api/servers/{server.id}", json=TERMINAL_ACCOUNTS)

    assert response.status_code == 200, response.text
    assert response.json()["connection_settings"]["terminal_accounts"] == ["ops"]


async def test_the_owner_sets_and_clears_the_command_account(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    url = f"/api/servers/{server.id}"
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(url, json={"connection_settings": {"command_account": "megoo-run"}})
        assert response.status_code == 200, response.text
        assert response.json()["connection_settings"]["command_account"] == "megoo-run"
        assert (await stored(server.id)).connection_settings["command_account"] == "megoo-run"

        cleared = await owner.patch(url, json={"connection_settings": {"command_account": ""}})

    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["connection_settings"]["command_account"] is None
    first, second = await edit_events()
    assert first.change["connection_settings"]["after"]["command_account"] == "megoo-run"
    assert second.change["connection_settings"]["after"]["command_account"] is None


async def test_an_address_edit_keeps_the_pin_and_drops_an_unpinned_candidate(api, clock):
    staging = await make_group("staging")
    candidate = await make_server(staging.id, "db-01")
    pinned = await make_server(staging.id, "db-02")
    key = hostkeys.openssh_line(asyncssh.generate_private_key("ssh-ed25519"))
    async with owner_session() as session:
        await session.execute(
            update(Server)
            .where(Server.id == candidate.id)
            .values(host_key_offered=key, host_key_offered_at=func.now())
        )
        await session.execute(
            update(Server).where(Server.id == pinned.id).values(host_key=key, host_key_pinned_at=func.now())
        )
        await session.commit()

    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        first = await owner.patch(f"/api/servers/{candidate.id}", json={"address": "10.0.0.2"})
        second = await owner.patch(f"/api/servers/{pinned.id}", json={"address": "10.0.0.3"})

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    async with owner_session() as session:
        dropped = await session.scalar(select(Server).where(Server.id == candidate.id))
    assert (dropped.host_key_offered, dropped.host_key_offered_at) == (None, None)
    assert second.json()["host_key_state"] == "pinned"
    assert second.json()["host_key_fingerprint"] == hostkeys.fingerprint(key)
    assert (await stored(pinned.id)).host_key == key


@pytest.mark.parametrize(
    ("os_before", "os_after", "offered"),
    [
        ("linux", "windows", lambda: hostkeys.openssh_line(asyncssh.generate_private_key("ssh-ed25519"))),
        ("windows", "linux", certificate_line),
    ],
    ids=["ssh_key_on_windows", "certificate_on_linux"],
)
async def test_an_os_edit_drops_an_unpinned_candidate(api, clock, os_before, os_after, offered):
    """The candidate was read over the old OS's protocol: pinned on the new one, it would block the server."""
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01", os=os_before)
    async with owner_session() as session:
        await session.execute(
            update(Server)
            .where(Server.id == server.id)
            .values(host_key_offered=offered(), host_key_offered_at=func.now())
        )
        await session.commit()

    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(f"/api/servers/{server.id}", json={"os": os_after})

    assert response.status_code == 200, response.text
    dropped = await stored(server.id)
    assert (dropped.os, dropped.host_key_offered, dropped.host_key_offered_at) == (os_after, None, None)


async def pin(server_id, line: str) -> None:
    async with owner_session() as session:
        await session.execute(
            update(Server)
            .where(Server.id == server_id)
            .values(
                host_key=line,
                host_key_pinned_at=func.now(),
                host_key_offered=line,
                host_key_offered_at=func.now(),
                host_key_changed_at=func.now(),
            )
        )
        await session.commit()


@pytest.mark.parametrize(
    "patch",
    [{"address": "10.0.0.9"}, {"port": 3390}, {"os": "linux"}],
)
async def test_moving_a_windows_server_clears_its_certificate(api, clock, patch):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    line = certificate_line()
    await pin(server.id, line)
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(f"/api/servers/{server.id}", json=patch)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["host_key_state"], body["host_key_fingerprint"], body["certificate"]) == ("not_pinned", None, None)
    row = await stored(server.id)
    assert (row.host_key, row.host_key_pinned_at, row.host_key_changed_at) == (None, None, None)
    assert (row.host_key_offered, row.host_key_offered_at) == (None, None)
    (changed,) = await edit_events()
    assert changed.change["host_key_fingerprint"] == {"before": hostkeys.fingerprint(line), "after": None}
    assert set(changed.change) == set(patch) | {"host_key_fingerprint"}


async def test_a_windows_server_renamed_keeps_its_certificate(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "win-01", os="windows", port=3389)
    line = certificate_line()
    await pin(server.id, line)
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(f"/api/servers/{server.id}", json={"name": "win-02"})

    assert response.status_code == 200, response.text
    assert (await stored(server.id)).host_key == line
    (changed,) = await edit_events()
    assert list(changed.change) == ["name"]


async def test_a_linux_server_turned_windows_drops_its_ssh_key(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    key = hostkeys.openssh_line(asyncssh.generate_private_key("ssh-ed25519"))
    await pin(server.id, key)
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(f"/api/servers/{server.id}", json={"os": "windows", "port": 3389})

    assert response.status_code == 200, response.text
    assert response.json()["host_key_state"] == "not_pinned"
    assert (await stored(server.id)).host_key is None
    (changed,) = await edit_events()
    assert changed.change["host_key_fingerprint"] == {"before": hostkeys.fingerprint(key), "after": None}


async def test_a_vnc_port_is_kept_on_linux_and_refused_on_windows(api, clock):
    staging = await make_group("staging")
    linux = await make_server(staging.id, "db-01")
    windows = await make_server(staging.id, "win-01", os="windows", port=3389)
    vnc = {"connection_settings": {"username": "megoo", "vnc_port": 5900}}
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        kept = await owner.patch(f"/api/servers/{linux.id}", json=vnc)
        refused = await owner.patch(f"/api/servers/{windows.id}", json=vnc)
        turned = await owner.patch(f"/api/servers/{linux.id}", json={"os": "windows"})

    assert kept.status_code == 200, kept.text
    assert kept.json()["connection_settings"]["vnc_port"] == 5900
    assert kept.json()["desktop_protocol"] == "vnc"
    assert (refused.status_code, refused.json()) == (422, {"detail": "vnc_port_on_windows"})
    assert (turned.status_code, turned.json()) == (422, {"detail": "vnc_port_on_windows"})
    assert (await stored(windows.id)).connection_settings.get("vnc_port") is None
    assert (await stored(linux.id)).os == "linux"
    assert len(await edit_events()) == 1


async def test_changing_tags_records_server_tags_changed(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01", tags=("web", "eu-west"))
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(f"/api/servers/{server.id}", json={"tags": ["Web", "db", "app"]})

    assert response.status_code == 200, response.text
    assert response.json()["tags"] == ["app", "db", "web"]
    (tags_changed,) = await edit_events()
    assert tags_changed.action == "server.tags_changed"
    assert tags_changed.change == {"tags": {"before": ["eu-west", "web"], "after": ["app", "db", "web"]}}
    assert tags_changed.result_detail is None


async def test_a_move_records_the_automatic_profile_it_removes_before_itself(api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    server = await monitored(staging.id, "db-01")
    await facts.run_pass()
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        renamed = await owner.patch(f"/api/servers/{server.id}", json={"name": "db-02"})
        assert (renamed.status_code, await events("kb_entry.deleted")) == (200, [])
        moved = await owner.patch(f"/api/servers/{server.id}", json={"group_id": str(production.id)})

    assert moved.status_code == 200, moved.text
    recorded = [action for action in await actions() if action in ("kb_entry.deleted", "server.moved")]
    assert recorded == ["kb_entry.deleted", "server.moved"]


async def test_one_save_with_fields_group_and_tags_records_three_events_in_order(api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    server = await make_server(staging.id, "db-01", tags=("web",))
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(
            f"/api/servers/{server.id}",
            json={"name": "db-02", "role": "db", "group_id": str(production.id), "tags": ["db"]},
        )

    assert response.status_code == 200, response.text
    assert (response.json()["name"], response.json()["group_name"], response.json()["tags"]) == (
        "db-02",
        "production",
        ["db"],
    )
    changed, moved, tags_changed = await edit_events()
    assert [changed.action, moved.action, tags_changed.action] == list(EDIT_ACTIONS)
    assert changed.change == {"name": {"before": "db-01", "after": "db-02"}, "role": {"before": None, "after": "db"}}
    assert moved.change == {"group": {"before": "staging", "after": "production"}}
    assert tags_changed.change == {"tags": {"before": ["web"], "after": ["db"]}}
    for event in (changed, moved, tags_changed):
        assert event.target_name == "db-02"
        assert event.context == {"server_group_id": str(production.id)}


@pytest.mark.parametrize(
    "patch",
    [
        {},
        {"name": "db-01", "port": 22, "os": "linux"},
        {"tags": ["Web", "eu-west"]},
        {"address": "DB-01.EXAMPLE.COM"},
        {"role": ""},
        {"connection_settings": {"username": "megoo"}},
        # A row stored before terminal accounts existed has none.
        {"connection_settings": {"username": "megoo", "terminal_accounts": []}},
    ],
)
async def test_a_save_that_changes_nothing_answers_409_no_change(api, clock, patch):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01", address="db-01.example.com", tags=("eu-west", "web"))
    before = await stored(server.id)
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(
            f"/api/servers/{server.id}", json=patch | ({"group_id": str(staging.id)} if patch else {})
        )

    assert (response.status_code, response.json()) == (409, {"detail": "no_change"})
    assert (await stored(server.id)).updated_at == before.updated_at
    assert await edit_events() == []


async def test_renaming_onto_a_taken_name_answers_409(api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    server = await make_server(staging.id, "db-01")
    await make_server(production.id, "db-02")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        taken = await owner.patch(f"/api/servers/{server.id}", json={"name": "DB-02"})
        assert (taken.status_code, taken.json()) == (409, {"detail": "server_name_taken"})
        assert await edit_events() == []

        # Its own name in another case is a rename.
        recased = await owner.patch(f"/api/servers/{server.id}", json={"name": "DB-01"})

    assert recased.status_code == 200, recased.text
    (changed,) = await edit_events()
    assert changed.change == {"name": {"before": "db-01", "after": "DB-01"}}


async def move(client, server_id, group_id):
    return await client.patch(f"/api/servers/{server_id}", json={"group_id": str(group_id)})


async def test_a_move_needs_admin_on_both_groups(api, clock):
    staging = await make_group("staging")
    production = await make_group("production")
    server = await make_server(staging.id, "db-01")
    async with (
        signed_in(api, clock, ADMIN) as (ada, both),
        signed_in(api, clock, "half@example.com") as (half, operator_there),
        signed_in(api, clock, "sam@example.com") as (sam, staging_only),
        signed_in(api, clock, OPERATOR) as (otto, production_operator),
    ):
        await add_grant(ada.id, staging.id, "admin")
        await add_grant(ada.id, production.id, "admin")
        await add_grant(half.id, staging.id, "admin")
        await add_grant(half.id, production.id, "operator")
        await add_grant(sam.id, staging.id, "admin")
        await add_grant(otto.id, production.id, "operator")

        refused = await move(operator_there, server.id, production.id)
        assert (refused.status_code, refused.json()) == (403, {"detail": "forbidden"})
        hidden = await move(staging_only, server.id, production.id)
        assert (hidden.status_code, hidden.json()) == (404, {"detail": "not_found"})
        assert (await stored(server.id)).server_group_id == staging.id
        denied = await events("access.denied")
        assert [(event.actor_id, event.target_id) for event in denied] == [
            (str(half.id), str(production.id)),
            (str(sam.id), str(production.id)),
        ]

        response = await move(both, server.id, production.id)
        assert response.status_code == 200, response.text
        assert (response.json()["group_id"], response.json()["group_name"]) == (str(production.id), "production")

        gone = await staging_only.get(f"/api/servers/{server.id}")
        assert (gone.status_code, gone.json()) == (404, {"detail": "not_found"})
        seen = await production_operator.get(f"/api/servers/{server.id}")
        assert seen.status_code == 200, seen.text

    (moved,) = await edit_events()
    assert (moved.action, moved.actor_id) == ("server.moved", str(ada.id))
    assert moved.change == {"group": {"before": "staging", "after": "production"}}
    assert moved.result_detail == {"from_group_id": str(staging.id), "to_group_id": str(production.id)}
    assert moved.context == {"server_group_id": str(production.id)}


async def test_an_operator_cannot_edit(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    async with signed_in(api, clock, OPERATOR) as (otto, client):
        await add_grant(otto.id, staging.id, "operator")
        response = await client.patch(f"/api/servers/{server.id}", json={"port": 2222})

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    assert (await stored(server.id)).port == 22
    assert await edit_events() == []


async def test_editing_a_server_that_does_not_exist_answers_404(api, clock):
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await owner.patch(f"/api/servers/{uuid4()}", json={"port": 2222})

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


async def test_the_owner_moving_into_a_missing_group_gets_422_unknown_group(api, clock):
    staging = await make_group("staging")
    server = await make_server(staging.id, "db-01")
    async with signed_in(api, clock, OWNER, "owner") as (_, owner):
        response = await move(owner, server.id, uuid4())

    assert (response.status_code, response.json()) == (422, {"detail": "unknown_group"})
    assert (await stored(server.id)).server_group_id == staging.id
    assert await edit_events() == []
