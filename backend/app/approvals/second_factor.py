"""The code an approval asks for: a current authenticator code, checked and counted as the code that opens a group's
terminals is (remote/verification.py). A recovery code is never tried."""

import re

from fastapi import Request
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

# An authenticator code; anything else, a recovery code too, is a wrong code the vault door is not asked about.
TOTP_CODE = re.compile(r"[0-9]{6}")


async def check(db: AsyncSession, request: Request, user: User, code: str, context: dict[str, str]) -> Refusal | None:
    """None when the code is right, recorded as auth.mfa_used for an approval. Wrong codes count towards the account's
    lock (401 wrong_code, or locked); a code the vault could not check is recorded but not counted. Every event carries
    `context`."""
    user = await lock_user(db, user.id)
    if is_locked(user, clock.now()):
        await _record_mfa_failed(db, request, user, reason=actions.LOCKED, mfa=True, method="totp", context=context)
        return Refusal(401, "locked")

    reason = await check_second_factor(db, user, code, "totp") if TOTP_CODE.fullmatch(code) else actions.WRONG_CODE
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
    await db.flush()
    await record(
        db,
        auth_event(
            request,
            actions.MFA_USED,
            actor_of(user),
            target=target_of(user),
            mfa=True,
            detail={"method": "totp", "purpose": "approval"},
            context=context,
        ),
    )
    return None
