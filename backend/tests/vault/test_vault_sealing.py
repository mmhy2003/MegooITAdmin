"""Sealing a vault-held value through the caller's own session: the API role reads the active public half and seals
to it, and only the private half opens the blob."""

from uuid import uuid4

import pytest
from conftest import owner_session
from sqlalchemy import text
from vault_helpers import register_test_key

from app.core.db import SessionLocal
from app.vault import sealing
from app.vault.crypto import blob_key_id, open_blob
from app.vault.keys import NoMasterKey

pytestmark = pytest.mark.usefixtures("clean_vault")


async def test_seal_value_uses_the_active_key():
    key = await register_test_key()
    async with owner_session() as session:
        active = (await session.execute(text("SELECT id FROM vault_keys WHERE retired_at IS NULL"))).scalar_one()
    row = uuid4()
    async with SessionLocal() as session:
        blob = await sealing.seal_value(session, "desktop-password", row, b"hunter2")
    assert blob_key_id(blob) == active
    assert open_blob(key, "desktop-password", str(row), blob) == b"hunter2"


async def test_seal_value_without_a_master_key_raises_no_master_key():
    async with SessionLocal() as session:
        with pytest.raises(NoMasterKey):
            await sealing.seal_value(session, "email-password", sealing.EMAIL_ROW, b"hunter2")
