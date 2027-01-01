"""Shared helpers of the vault door's tests: the seven callers' tokens, the vault door app with them, a client of it
that calls from 127.0.0.1, a caller's VaultDoor pointed at it in-process, the tests' own opening of a blob, and a
stand-in door that hands over the platform's SSH key."""

from conftest import owner_session
from httpx import ASGITransport, AsyncClient, ConnectError, MockTransport, Request, Response
from sqlalchemy import text

from app.core.config import Settings, get_settings
from app.executor.vault_door import create_vault_app
from app.vault import keys
from app.vault.crypto import open_blob
from app.vault.door import VaultDoor, VaultUnavailable
from app.vault.value import SecretValue

# The callers' tokens in tests. Never a real installation's tokens.
BACKEND_TOKEN = "b" * 40
COLLECTOR_TOKEN = "c" * 40
LOGS_TOKEN = "l" * 40
GATEWAY_TOKEN = "g" * 40
AGENT_TOKEN = "a" * 40
RELAY_TOKEN = "r" * 40
INDEXER_TOKEN = "i" * 40


def vault_settings() -> Settings:
    """The settings with the seven callers' tokens."""
    return get_settings().model_copy(
        update={
            "vault_token_backend": BACKEND_TOKEN,
            "vault_token_collector": COLLECTOR_TOKEN,
            "vault_token_logs": LOGS_TOKEN,
            "vault_token_gateway": GATEWAY_TOKEN,
            "vault_token_agent": AGENT_TOKEN,
            "vault_token_relay": RELAY_TOKEN,
            "vault_token_indexer": INDEXER_TOKEN,
        }
    )


def vault_app(executor_sessions):
    """The vault door with the test tokens, the executor role's sessions and this run's master key."""
    return create_vault_app(vault_settings(), sessions=executor_sessions, private_half=keys.load_key_file())


def vault_client(app, token: str | None = None) -> AsyncClient:
    """A client of the vault door that calls from 127.0.0.1, sending `Bearer <token>` when a token is given."""
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    return AsyncClient(
        transport=ASGITransport(app, client=("127.0.0.1", 50000)), base_url="http://vault-door", headers=headers
    )


def caller_door(app, token: str | None = BACKEND_TOKEN) -> VaultDoor:
    """A caller's client of the vault door app, in-process, calling from 127.0.0.1: the backend's unless told."""
    return VaultDoor("http://vault-door", token, transport=ASGITransport(app, client=("127.0.0.1", 50000)))


def refusing_door() -> VaultDoor:
    """A caller's door to a vault door that is down: every connection is refused."""

    def refuse(request: Request) -> Response:
        raise ConnectError("connection refused", request=request)

    return VaultDoor("http://vault-door:8101", BACKEND_TOKEN, transport=MockTransport(refuse))


def open_column(purpose: str, bound_to, blob: bytes) -> bytes:
    """Opens a sealed blob with this run's master key, for a test's own asserts."""
    return open_blob(keys.load_key_file(), purpose, str(bound_to), blob)


async def forget_master_key() -> None:
    """Deletes every registered master key as the owner, for a test that needs a vault without one."""
    async with owner_session() as session:
        await session.execute(text("DELETE FROM vault_keys"))
        await session.commit()


class KeyDoor:
    """A stand-in for door() that answers ssh_key() with this run's platform key and counts the asks. Its first
    `unanswered` asks raise VaultUnavailable, as a door that is down does; a test may change that number."""

    def __init__(self, platform_ssh_key, *, unanswered: int = 0) -> None:
        self.asks = 0
        self.unanswered = unanswered
        self._key = platform_ssh_key

    async def ssh_key(self) -> tuple[SecretValue, str]:
        self.asks += 1
        if self.asks <= self.unanswered:
            raise VaultUnavailable("the vault door did not answer for ssh-key")
        return SecretValue(self._key.openssh), self._key.public_line
