"""Host command, run in the backend container: python -m app.ssh.cli public-key [--commands]. It reads the public half
from platform_ssh_keys, where the executor stores the platform's SSH key and the commands key at its first start."""

import argparse
import asyncio
import sys

from app.core.db import SessionLocal, engine
from app.ssh import keys


async def public_key(commands: bool = False) -> int:
    try:
        async with SessionLocal() as session:
            line = await keys.commands_public_key(session) if commands else await keys.public_key(session)
    except keys.KeyNotReady as error:
        print(error, file=sys.stderr)
        return 1
    if line is None:
        print("The commands key is not made yet: the executor makes it at its start.", file=sys.stderr)
        return 1
    print(line)
    return 0


async def _run(commands: bool) -> int:
    try:
        return await public_key(commands)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.ssh.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    public = commands.add_parser("public-key", help="Print the platform's SSH public key, for authorized_keys")
    public.add_argument(
        "--commands", action="store_true", help="Print the commands key, for a command account's authorized_keys"
    )
    args = parser.parse_args(argv)
    return asyncio.run(_run(args.commands))


if __name__ == "__main__":
    sys.exit(main())
