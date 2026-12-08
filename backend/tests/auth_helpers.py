"""Shared helpers of the auth tests: accounts, codes, server groups, servers, grants and the audit events they
record."""

import base64
import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pyotp
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from conftest import owner_session
from httpx import AsyncClient
from sqlalchemy import inspect, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.access.models import RoleGrant
from app.access.permissions import USUAL, GroupRole, Permission
from app.audit import AuditEvent
from app.auth import clock, totp
from app.auth.models import RecoveryCode, SetupCode, User
from app.auth.passwords import hash_password
from app.auth.recovery import hash_code
from app.core.db import SessionLocal
from app.inventory.models import Server, ServerGroup, ServerTag
from app.vault import keys
from app.vault.crypto import load_public_half, seal_blob

EMAIL = "owner@example.com"
NAME = "Olive Owner"
PASSWORD = "correct horse battery staple"


async def make_user(
    *,
    email: str = EMAIL,
    name: str = NAME,
    password: str | None = PASSWORD,
    enrolled: bool = True,
    platform_role: str | None = "owner",
    disabled: bool = False,
    recovery_codes: list[str] = (),
) -> tuple[User, str | None]:
    """Inserts an account through the API role. Returns it and its plain TOTP secret (None when not enrolled), stored
    sealed to this run's master key. `password=None` stores no hash, as for an invited account; `disabled` disables the
    account now."""
    async with SessionLocal() as session:
        user = User(
            email=email,
            name=name,
            password_hash=None if password is None else await hash_password(password),
            platform_role=platform_role,
            disabled_at=clock.now() if disabled else None,
            password_changed_at=clock.now(),
        )
        session.add(user)
        await session.flush()
        secret = None
        if enrolled:
            secret = totp.new_secret()
            user.totp_secret = await seal_totp_secret(user.id, secret)
            user.totp_confirmed_at = clock.now()
        session.add_all(RecoveryCode(user_id=user.id, code_hash=hash_code(code)) for code in recovery_codes)
        await session.commit()
        return user, secret


async def seal_totp_secret(user_id: uuid.UUID, secret: str) -> bytes:
    """The secret sealed to this run's master key, the one the in-process vault door opens with, whichever key a test
    made active or removed, and without registering one. The blob names the key's vault_keys row when there is one
    (the vault door does not compare it), else the nil ID."""
    path = keys.key_path()
    key = keys.load_key_file(path) if path.exists() else keys.create_key_file(path)
    async with owner_session() as session:
        row_id = await session.scalar(
            text("SELECT id FROM vault_keys WHERE public_key = :key"), {"key": key.public_half()}
        )
    public_half = load_public_half(key.public_half())
    return seal_blob(public_half, row_id or uuid.UUID(int=0), "totp-secret", str(user_id), secret.encode())


def code_for(secret: str, at: datetime) -> str:
    return pyotp.TOTP(secret).at(at)


async def sign_in(api, clock, secret: str, *, email: str = EMAIL, password: str = PASSWORD) -> None:
    """Signs the client in with the password and a TOTP code, then moves the clock on so the next code is new."""
    response = await api.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    response = await api.post("/api/auth/login/mfa", json={"code": code_for(secret, clock.now), "method": "totp"})
    assert response.status_code == 200, response.text
    clock.advance(seconds=30)


async def actions() -> list[str]:
    """The actions of audit_log, oldest first."""
    async with SessionLocal() as session:
        return list((await session.scalars(select(AuditEvent.action).order_by(AuditEvent.seq))).all())


async def events(action: str) -> list[AuditEvent]:
    async with SessionLocal() as session:
        query = select(AuditEvent).where(AuditEvent.action == action).order_by(AuditEvent.seq)
        return list((await session.scalars(query)).all())


async def audit_rows() -> list[str]:
    """Every audit_log row, all its columns, as JSON."""
    async with SessionLocal() as session:
        rows = (await session.scalars(select(AuditEvent).order_by(AuditEvent.seq))).all()
        columns = [c.key for c in inspect(AuditEvent).column_attrs]
        return [json.dumps({key: getattr(row, key) for key in columns}, default=str) for row in rows]


async def load_user(email: str = EMAIL) -> User:
    """A fresh read of the account, past any session's identity map."""
    async with SessionLocal() as session:
        return (await session.scalars(select(User).where(User.email == email))).one()


async def put_setup_code(code: str, failed_attempts: int = 0) -> None:
    """Stores the hash of `code` as the setup code, replacing any earlier one."""
    values = {"code_hash": hash_code(code), "failed_attempts": failed_attempts}
    async with SessionLocal() as session:
        await session.execute(
            insert(SetupCode).values(id=1, **values).on_conflict_do_update(index_elements=["id"], set_=values)
        )
        await session.commit()


def other_client(api) -> AsyncClient:
    """A second browser on the same app."""
    return AsyncClient(transport=api._transport, base_url="http://test")


async def make_group(name: str, description: str | None = None) -> ServerGroup:
    async with SessionLocal() as session:
        group = ServerGroup(name=name, description=description)
        session.add(group)
        await session.commit()
        return group


async def add_grant(user_id: uuid.UUID, group_id: uuid.UUID, role: str = "admin", **switches: bool) -> RoleGrant:
    """Gives the person `role` in the group with the role's usual switches, each one overridable by name."""
    values = {p.value: p in USUAL[GroupRole(role)] for p in Permission} | switches
    async with SessionLocal() as session:
        grant = RoleGrant(user_id=user_id, server_group_id=group_id, role=role, **values)
        session.add(grant)
        await session.commit()
        return grant


async def set_switch(grant_id: uuid.UUID, name: str, value: bool) -> None:
    async with SessionLocal() as session:
        await session.execute(update(RoleGrant).where(RoleGrant.id == grant_id).values({name: value}))
        await session.commit()


@asynccontextmanager
async def signed_in(api, clock, email: str, platform_role: str | None = None):
    """A signed-in browser of a new account named after the email, and the account."""
    user, secret = await make_user(email=email, name=email.split("@")[0], platform_role=platform_role)
    async with other_client(api) as client:
        await sign_in(client, clock, secret, email=email)
        yield user, client


async def make_server(
    group_id: uuid.UUID,
    name: str,
    *,
    address: str = "10.0.0.1",
    os: str = "linux",
    port: int = 22,
    role: str | None = None,
    tags: tuple[str, ...] = (),
) -> Server:
    """Inserts a server and its tags through the API role, without events."""
    async with SessionLocal() as session:
        server = Server(server_group_id=group_id, name=name, address=address, os=os, port=port, role=role)
        session.add(server)
        await session.flush()
        session.add_all(ServerTag(server_id=server.id, tag=tag) for tag in tags)
        await session.commit()
        return server


async def pin_host_key(client: AsyncClient, server_id) -> dict:
    """Fetches the server's key and pins it with the fingerprint fetched. Returns the server."""
    fetched = await client.post(f"/api/servers/{server_id}/host-key/fetch")
    assert fetched.status_code == 200 and fetched.json()["ok"], fetched.text
    pinned = await client.put(f"/api/servers/{server_id}/host-key", json={"fingerprint": fetched.json()["fingerprint"]})
    assert pinned.status_code == 200, pinned.text
    return pinned.json()


def certificate_line(common_name: str = "desktop", days: int = 30) -> str:
    """A self-signed certificate, as an RDP server serves one, as the line a server's host key holds."""
    private = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=days))
        .sign(private, hashes.SHA256())
    )
    return "x509 " + base64.b64encode(certificate.public_bytes(serialization.Encoding.DER)).decode()
