"""Shared helpers of the vault door's tests: the three callers' tokens, the vault door app with them, and a client of
it that calls from 127.0.0.1."""

from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.executor.vault_door import create_vault_app
from app.vault import keys

# The callers' tokens in tests. Never a real installation's tokens.
BACKEND_TOKEN = "b" * 40
COLLECTOR_TOKEN = "c" * 40
LOGS_TOKEN = "l" * 40


def vault_settings() -> Settings:
    """The settings with the three callers' tokens."""
    return get_settings().model_copy(
        update={
            "vault_token_backend": BACKEND_TOKEN,
            "vault_token_collector": COLLECTOR_TOKEN,
            "vault_token_logs": LOGS_TOKEN,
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
