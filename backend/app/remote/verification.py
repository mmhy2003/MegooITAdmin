"""The second factor of a group's terminals: a current authenticator code, checked as the recovery-codes route
checks it, keeps one signed-in browser verified for the group for FRESH_FOR."""

from datetime import datetime, timedelta
from uuid import UUID

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record
from app.auth import actions, clock
from app.auth.models import User
from app.auth.service import (
    Refusal,
    _record_mfa_failed,
    actor_of,
    auth_event,
    check_second_factor,
    fail_attempt,
    is_locked,
    lock_user,
    not_counted,
    register_success,
    target_of,
)
from app.remote.models import SessionVerification

FRESH_FOR = timedelta(minutes=10)


async def verify_code(
    db: AsyncSession, request: Request, user: User, auth_session_id: UUID, group_id: UUID, code: str
) -> datetime | Refusal:
    """Checks a TOTP code for the group. A right one verifies this browser for the group and returns until when.
    Wrong codes count towards the account's lock; a code the vault could not check is not counted. Every event carries
    the group."""
    context = {"server_group_id": str(group_id)}
    user = await lock_user(db, user.id)
    now = clock.now()
    if is_locked(user, now):
        await _record_mfa_failed(db, request, user, reason=actions.LOCKED, mfa=True, method="totp", context=context)
        return Refusal(401, "locked")

    reason = await check_second_factor(db, user, code, "totp")
    if reason in (actions.UNDECRYPTABLE, actions.VAULT_UNAVAILABLE):
        # Not counted: the code may be right; the key changed, or the vault did not answer.
        await _record_mfa_failed(db, request, user, reason=reason, mfa=True, method="totp", context=context)
        return not_counted(reason)
    if reason is not None:
        locked = await fail_attempt(
            db, request, user, action=actions.MFA_FAILED, reason=reason, mfa=True, method="totp", context=context
        )
        return Refusal(401, "locked" if locked else "wrong_code")

    register_success(user)
    await db.execute(
        insert(SessionVerification)
        .values(auth_session_id=auth_session_id, server_group_id=group_id, verified_at=now)
        .on_conflict_do_update(constraint="session_verifications_pkey", set_={"verified_at": now})
    )
    await db.flush()
    await record(
        db,
        auth_event(
            request,
            actions.MFA_USED,
            actor_of(user),
            target=target_of(user),
            mfa=True,
            detail={"method": "totp", "purpose": "remote_access"},
            context=context,
        ),
    )
    return now + FRESH_FOR


async def fresh_until(db: AsyncSession, auth_session_id: UUID, group_id: UUID) -> datetime | None:
    """Until when this browser's last code for the group holds, or None when it gave none in the last FRESH_FOR."""
    verified_at = await db.scalar(
        select(SessionVerification.verified_at).where(
            SessionVerification.auth_session_id == auth_session_id, SessionVerification.server_group_id == group_id
        )
    )
    if verified_at is None or verified_at + FRESH_FOR <= clock.now():
        return None
    return verified_at + FRESH_FOR
