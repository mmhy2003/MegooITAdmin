"""Host commands, run in the backend container: python -m app.ssh.cli ensure-key | public-key. They still read the old
key file, which the executor takes over into the vault at its start."""

import argparse
import os
import sys
from pathlib import Path

import asyncssh

from app.core.config import get_settings
from app.vault.platform_key import KEY_COMMENT, KeyFileError, check_key_file


def key_path() -> Path:
    return Path(get_settings().ssh_key_file)


def ensure_key() -> int:
    path = key_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        check_key_file(path)
        print(f"The platform's SSH key is in {path}.")
        return 0
    key = asyncssh.generate_private_key("ssh-ed25519", comment=KEY_COMMENT)
    with os.fdopen(fd, "wb") as file:
        file.write(key.export_private_key("openssh"))
    print(f"Created the platform's SSH key in {path}. Put its public key on every server: make ssh-public-key")
    return 0


def public_key() -> int:
    path = key_path()
    if not path.exists():
        raise KeyFileError(
            f"The platform's SSH key {path} is missing. Restart the backend to make a new one, then put its public "
            "key on every server."
        )
    check_key_file(path)
    print(asyncssh.read_private_key(path).export_public_key("openssh").decode().strip())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.ssh.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ensure-key", help="Make the platform's SSH key if there is none, and check its mode")
    commands.add_parser("public-key", help="Print the platform's SSH public key, for authorized_keys")
    args = parser.parse_args(argv)
    try:
        return ensure_key() if args.command == "ensure-key" else public_key()
    except KeyFileError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
