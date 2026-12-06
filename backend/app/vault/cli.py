"""Executor commands: python -m app.vault.cli init-key. It runs as megooitadmin_executor, the only role that may
register the master key's public half."""

import argparse
import asyncio
import sys

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.vault import keys
from app.vault.crypto import VaultError

_MESSAGES = {
    keys.InitResult.CREATED: (
        "Created the vault's master key in {path} and registered its public half ({fp}). Back this file up: without "
        "it no stored secret can be opened."
    ),
    keys.InitResult.REGISTERED: "Registered the public half of the vault's master key in {path} ({fp}).",
    keys.InitResult.CONFIRMED: "The vault's master key in {path} matches the registered one ({fp}).",
}


async def _init(url: str) -> tuple[keys.InitResult, str]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            result = await keys.init_key(session)
            await session.commit()
        return result
    finally:
        await engine.dispose()


def init_key() -> int:
    url = get_settings().database_executor_url
    if not url:
        print("DATABASE_EXECUTOR_URL is not set: init-key runs as megooitadmin_executor.", file=sys.stderr)
        return 1
    result, fp = asyncio.run(_init(url))
    print(_MESSAGES[result].format(path=keys.key_path(), fp=fp))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.vault.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "init-key",
        help="Make the vault's master key if there is none and register its public half, as megooitadmin_executor",
    )
    parser.parse_args(argv)
    try:
        return init_key()
    except VaultError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
