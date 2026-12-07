"""The platform's SSH key as a caller holds it: asked from the vault door once, then kept in memory; and its public
half read from platform_ssh_keys."""

import asyncio
from types import SimpleNamespace

import pytest
from conftest import owner_session
from sqlalchemy import text
from vault_door_helpers import KeyDoor

from app.core.db import SessionLocal
from app.ssh import keys
from app.vault.door import VaultUnavailable, use_door


async def test_client_key_asks_once_and_keeps_it(no_held_key, platform_ssh_key):
    door = KeyDoor(platform_ssh_key)
    use_door(door)

    first = await keys.client_key()
    second = await keys.client_key()

    assert door.asks == 1
    assert first is second
    assert first.public_data == platform_ssh_key.key.public_data


async def test_callers_at_once_make_one_ask(no_held_key, platform_ssh_key):
    door = KeyDoor(platform_ssh_key)
    use_door(door)

    held = await asyncio.gather(*(keys.client_key() for _ in range(5)))

    assert door.asks == 1
    assert all(key is held[0] for key in held)


async def test_an_unanswered_door_is_tried_again_next_time(no_held_key, platform_ssh_key):
    door = KeyDoor(platform_ssh_key, unanswered=1)
    use_door(door)

    with pytest.raises(VaultUnavailable):
        await keys.client_key()
    key = await keys.client_key()

    assert door.asks == 2
    assert key.public_data == platform_ssh_key.key.public_data


async def test_a_key_that_does_not_import_is_vault_unavailable(no_held_key, platform_ssh_key):
    door = KeyDoor(SimpleNamespace(openssh=b"not a key", public_line="ssh-ed25519 AAAA"))
    use_door(door)

    with pytest.raises(VaultUnavailable) as raised:
        await keys.client_key()
    assert raised.value.__suppress_context__  # from None: asyncssh's error stays out of the traceback

    use_door(KeyDoor(platform_ssh_key))
    assert (await keys.client_key()).public_data == platform_ssh_key.key.public_data


async def test_a_held_key_needs_no_door(no_held_key, platform_ssh_key):
    door = KeyDoor(platform_ssh_key, unanswered=1)
    use_door(door)
    keys.hold(platform_ssh_key.key)

    assert await keys.client_key() is platform_ssh_key.key
    assert door.asks == 0


async def test_public_key_reads_the_stored_line(vault_door, platform_ssh_key):
    async with SessionLocal() as session:
        assert await keys.public_key(session) == platform_ssh_key.public_line


async def test_no_stored_key_is_not_ready(vault_door):
    async with owner_session() as session:
        await session.execute(text("DELETE FROM platform_ssh_keys"))
        await session.commit()

    async with SessionLocal() as session:
        with pytest.raises(keys.KeyNotReady):
            await keys.public_key(session)
