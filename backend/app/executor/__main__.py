"""python -m app.executor: the executor's process. It makes or checks the vault's master key, makes or takes over the
platform's SSH key, then serves two doors: the execution door on its address on the exec network, and the vault door on
its address on the vault network. When either door stops, the other is stopped too. A failed start exits with status
1, so that Compose restarts the executor."""

import asyncio
import logging
import sys
from pathlib import Path

import asyncssh
import uvicorn

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.executor.auth import check_token_setting
from app.executor.main import create_app, exec_address, vault_address
from app.executor.vault_auth import check_vault_tokens
from app.executor.vault_door import create_vault_app
from app.ssh import keys as ssh_keys
from app.vault import keys, platform_key
from app.vault.cli import _MESSAGES
from app.vault.crypto import VaultError

logger = logging.getLogger("app.executor")


async def _start() -> None:
    settings = get_settings()
    async with SessionLocal() as session:
        result, fp = await keys.init_key(session)
        await session.commit()
    logger.info(_MESSAGES[result].format(path=keys.key_path(), fp=fp))
    key = keys.load_key_file()
    outcome, fp = await platform_key.ensure(SessionLocal, key, Path(settings.ssh_key_file))
    log = logger.warning if outcome is platform_key.Outcome.CONFLICT else logger.info
    log("The platform SSH key %s: %s.", fp, outcome)
    # The executor opens the key itself, and holds it for its own sign-ins: it never asks its own vault door.
    async with SessionLocal() as session:
        private, _ = await platform_key.open_key(session, key)
    ssh_keys.hold(asyncssh.import_private_key(private))
    execution = uvicorn.Config(
        create_app(settings, private_half=key),
        host=exec_address(settings.database_url),
        port=settings.executor_port,
        proxy_headers=False,
        log_level="info",
    )
    vault = uvicorn.Config(
        create_vault_app(settings, private_half=key),
        host=vault_address(settings.vault_door_host),
        port=settings.vault_door_port,
        proxy_headers=False,
        log_level="info",
    )
    await _serve([uvicorn.Server(execution), uvicorn.Server(vault)])


async def _serve(servers: list[uvicorn.Server]) -> None:
    """Runs the servers until one of them ends, then stops the others and fails the start. On a stop signal uvicorn
    re-raises the signal once its server is down, so the process ends by the signal before this raises."""
    tasks = {asyncio.create_task(server.serve()) for server in servers}
    _, running = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for server in servers:
        server.should_exit = True
    await asyncio.gather(*running, return_exceptions=True)
    raise RuntimeError("A door of the executor stopped, so the executor stopped.")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = get_settings()
        check_token_setting(settings)
        check_vault_tokens(settings)
        asyncio.run(_start())
    except (VaultError, RuntimeError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
    except Exception:
        logger.exception("The executor failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
