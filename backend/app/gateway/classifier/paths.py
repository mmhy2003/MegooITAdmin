"""The paths known to hold secrets, and whether a command names one.

A step that names one is flagged `secret_path`: its output may hold a secret, so no allowlist entry covers it.
"""

import posixpath

from app.gateway.classifier.parse import parse
from app.gateway.classifier.rules import known_program

_KEY_FILES = {"id_rsa", "id_ecdsa", "id_ed25519", "id_dsa"}
_KEY_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
_SECRET_FILES = {"/etc/shadow", "/etc/gshadow", "/etc/sudoers"}
_SECRET_DIRS = ("/etc/ssl/private/",)


def is_secret_path(path: str) -> bool:
    """Whether `path` is a known secret file: a `.env` or `.env.*`, a private SSH key, a certificate's key or
    bundle, the shadow files, sudoers, or anything under `/etc/ssl/private/`."""
    if not path:
        return False
    normal = posixpath.normpath(path)
    name = posixpath.basename(normal)
    return (
        name == ".env"
        or name.startswith(".env.")
        or name in _KEY_FILES
        or name.endswith(_KEY_SUFFIXES)
        or normal in _SECRET_FILES
        or normal.startswith(_SECRET_DIRS)
    )


def mentions_secret_path(command: str) -> bool:
    """Whether any word of any part of `command`, the value of an `--option=value` or a redirect's target is a
    known secret path."""
    for part in parse(command, known_program).parts:
        for word in part.argv + part.redirects:
            if is_secret_path(word) or ("=" in word and is_secret_path(word.split("=", 1)[1])):
                return True
    return False
