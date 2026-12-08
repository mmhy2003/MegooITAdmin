import uuid
from contextlib import asynccontextmanager
from datetime import timedelta

import pyotp
from auth_helpers import add_grant, code_for, events, load_user, make_group, make_user, other_client, sign_in
from conftest import owner_session
from sqlalchemy import select, text
from vault_door_helpers import refusing_door

from app.auth.models import AuthSession
from app.core.db import SessionLocal
from app.remote import verification
from app.remote.models import SessionVerification
from app.vault.door import use_door
from app.vault.sealing import seal_value

EMAIL = "ola@example.com"


def url(group_id) -> str:
    return f"/api/server-groups/{group_id}/second-factor"


def wrong_code_for(secret: str, at) -> str:
    """A 6-digit code that matches none of the steps the check accepts at `at`."""
    totp = pyotp.TOTP(secret)
    accepted = {totp.at(at + timedelta(seconds=drift)) for drift in (-30, 0, 30)}
    return next(code for code in (f"{n:06d}" for n in range(1000)) if code not in accepted)


@asynccontextmanager
async def operator(api, clock, *groups, connect_ssh: bool = True, connect_rdp: bool = True):
    """A signed-in browser of an Operator in each group, the account and its plain TOTP secret."""
    user, secret = await make_user(email=EMAIL, name="ola", platform_role=None)
    for group in groups:
        await add_grant(user.id, group.id, "operator", connect_ssh=connect_ssh, connect_rdp=connect_rdp)
    async with other_client(api) as client:
        await sign_in(client, clock, secret, email=EMAIL)
        yield user, secret, client


async def verifications() -> list[SessionVerification]:
    async with SessionLocal() as db:
        return list((await db.scalars(select(SessionVerification))).all())


async def fresh_until(auth_session_id, group_id):
    async with SessionLocal() as db:
        return await verification.fresh_until(db, auth_session_id, group_id)


def refused(response, reason: str) -> None:
    assert (response.status_code, response.json()) == (401, {"detail": reason})


async def test_a_right_code_opens_the_group_for_10_minutes_and_is_recorded(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (user, secret, client):
        response = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})

    assert response.status_code == 200, response.text
    fresh = clock.now + timedelta(minutes=10)
    assert response.json() == {"fresh_until": fresh.isoformat().replace("+00:00", "Z")}
    (used,) = [event for event in await events("auth.mfa_used") if event.context]
    assert (used.actor_id, used.result, used.mfa) == (str(user.id), "success", True)
    assert used.context == {"server_group_id": str(group.id)}
    assert used.result_detail == {"method": "totp", "purpose": "remote_access"}
    (row,) = await verifications()
    assert (row.server_group_id, row.verified_at) == (group.id, clock.now)
    assert (await fresh_until(row.auth_session_id, group.id)) == fresh


async def test_the_code_stays_fresh_until_10_minutes_have_passed(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (_, secret, client):
        response = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})
    assert response.status_code == 200, response.text
    (row,) = await verifications()
    given = clock.now

    clock.advance(minutes=9, seconds=59)
    assert (await fresh_until(row.auth_session_id, group.id)) == given + timedelta(minutes=10)
    clock.advance(seconds=1)
    assert (await fresh_until(row.auth_session_id, group.id)) is None


async def test_a_new_code_later_moves_the_time_on(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (_, secret, client):
        first = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})
        clock.advance(minutes=5)
        second = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})

    assert (first.status_code, second.status_code) == (200, 200)
    (row,) = await verifications()
    assert row.verified_at == clock.now


async def test_the_same_code_again_is_a_wrong_code(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (_, secret, client):
        code = code_for(secret, clock.now)
        first = await client.post(url(group.id), json={"code": code})
        again = await client.post(url(group.id), json={"code": code})

    assert first.status_code == 200, first.text
    refused(again, "wrong_code")


async def test_a_wrong_code_is_refused_and_recorded_with_the_group(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (user, secret, client):
        response = await client.post(url(group.id), json={"code": wrong_code_for(secret, clock.now)})

    refused(response, "wrong_code")
    (failed,) = await events("auth.mfa_failed")
    assert (failed.actor_id, failed.result) == (str(user.id), "failure")
    assert failed.context == {"server_group_id": str(group.id)}
    assert failed.result_detail == {"reason": "wrong_code", "method": "totp"}
    assert (await load_user(EMAIL)).failed_attempts == 1
    assert await verifications() == []


async def test_five_wrong_codes_lock_the_account(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (_, secret, client):
        answers = [
            await client.post(url(group.id), json={"code": wrong_code_for(secret, clock.now)}) for _ in range(5)
        ]
        right = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})

    for answer in answers[:4]:
        refused(answer, "wrong_code")
    refused(answers[4], "locked")
    (locked,) = await events("auth.account_locked")
    assert locked.context == {"server_group_id": str(group.id)}
    refused(right, "locked")
    assert (await events("auth.mfa_failed"))[-1].result_detail == {"reason": "locked", "method": "totp"}
    assert await verifications() == []


async def test_an_undecryptable_secret_is_refused_without_counting(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (_, secret, client):
        async with SessionLocal() as db:
            # Sealed for another person: it does not open as this one's.
            moved = await seal_value(db, "totp-secret", uuid.uuid4(), secret.encode())
        async with owner_session() as db:
            await db.execute(text("UPDATE users SET totp_secret = :blob"), {"blob": moved})
            await db.commit()
        response = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})

    refused(response, "undecryptable")
    assert (await load_user(EMAIL)).failed_attempts == 0
    (failed,) = await events("auth.mfa_failed")
    assert failed.result_detail == {"reason": "undecryptable", "method": "totp"}
    assert failed.context == {"server_group_id": str(group.id)}
    assert await verifications() == []


async def test_a_code_with_the_door_down_gives_503_and_is_not_counted(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (_, secret, client):
        use_door(refusing_door())
        response = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})

    assert (response.status_code, response.json()) == (503, {"detail": "vault_unavailable"})
    assert (await load_user(EMAIL)).failed_attempts == 0
    (failed,) = await events("auth.mfa_failed")
    assert failed.result_detail == {"reason": "vault_unavailable", "method": "totp"}
    assert failed.context == {"server_group_id": str(group.id)}
    assert await verifications() == []


async def test_another_browser_of_the_same_person_is_not_covered(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (user, secret, client):
        async with other_client(api) as second:
            await sign_in(second, clock, secret, email=EMAIL)
            response = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})

    assert response.status_code == 200, response.text
    (row,) = await verifications()
    async with SessionLocal() as db:
        ids = set((await db.scalars(select(AuthSession.id).where(AuthSession.user_id == user.id))).all())
    (other,) = ids - {row.auth_session_id}
    assert (await fresh_until(other, group.id)) is None


async def test_a_code_for_one_group_does_not_cover_another(api, clock):
    production = await make_group("production")
    staging = await make_group("staging")
    async with operator(api, clock, production, staging) as (_, secret, client):
        response = await client.post(url(production.id), json={"code": code_for(secret, clock.now)})

    assert response.status_code == 200, response.text
    (row,) = await verifications()
    assert (await fresh_until(row.auth_session_id, production.id)) is not None
    assert (await fresh_until(row.auth_session_id, staging.id)) is None


async def test_connect_desktop_alone_gives_the_code(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group, connect_ssh=False) as (_, secret, client):
        response = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})

    assert response.status_code == 200, response.text
    assert len(await verifications()) == 1


async def test_without_connect_ssh_or_connect_desktop_the_answer_is_403(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group, connect_ssh=False, connect_rdp=False) as (user, secret, client):
        response = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    assert await verifications() == []
    [denied] = await events("access.denied")
    assert (denied.actor_id, denied.result_detail) == (
        str(user.id),
        {"required": "connect_ssh|connect_rdp", "route": "POST /api/server-groups/{group_id}/second-factor"},
    )


async def test_a_group_the_person_does_not_see_is_404(api, clock):
    group = await make_group("production")
    hidden = await make_group("finance")
    async with operator(api, clock, group) as (_, secret, client):
        response = await client.post(url(hidden.id), json={"code": code_for(secret, clock.now)})

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await verifications() == []


async def test_signing_out_removes_the_verification(api, clock):
    group = await make_group("production")
    async with operator(api, clock, group) as (_, secret, client):
        response = await client.post(url(group.id), json={"code": code_for(secret, clock.now)})
        assert response.status_code == 200, response.text
        assert len(await verifications()) == 1
        logout = await client.post("/api/auth/logout")

    assert logout.status_code == 200, logout.text
    assert await verifications() == []
