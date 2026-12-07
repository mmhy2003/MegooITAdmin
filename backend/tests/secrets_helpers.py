"""Shared helpers of the secrets API tests."""

from contextlib import asynccontextmanager

from auth_helpers import make_user, other_client, sign_in


@asynccontextmanager
async def person(api, clock, email: str, platform_role: str | None = None):
    """A signed-in browser of a new account, and the account."""
    user, secret = await make_user(email=email, name=email.split("@")[0], platform_role=platform_role)
    async with other_client(api) as client:
        await sign_in(client, clock, secret, email=email)
        yield user, client
