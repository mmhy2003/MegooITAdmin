"""python -m app.executor: the executor's process. It makes or checks the vault's master key, then serves the door on
its address on the exec network only. A failed start exits with status 1, so that Compose restarts the executor."""

import asyncio
import logging
import sys

import uvicorn

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.executor.auth import check_token_setting
from app.executor.main import create_app, exec_address
from app.vault import keys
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
    address = exec_address(settings.database_url)
    config = uvicorn.Config(
        create_app(settings, private_half=key),
        host=address,
        port=settings.executor_port,
        proxy_headers=False,
        log_level="info",
    )
    await uvicorn.Server(config).serve()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        check_token_setting(get_settings())
        asyncio.run(_start())
    except (VaultError, RuntimeError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
    except Exception:
        logger.exception("The executor failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
