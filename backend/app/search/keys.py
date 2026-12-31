"""The two keys of Meilisearch besides the master key. Meilisearch derives a key's value from the master key and the
key's ID, so whoever holds the master key works the value out without asking. Each service does so at its start and
then drops the master key. `python -m app.search.keys search` prints the search key's value for the entrypoint."""

import hashlib
import hmac
import os
import sys
from dataclasses import dataclass

from app.search.indexes import INDEXES, next_name


@dataclass(frozen=True)
class Key:
    uid: str  # fixed: another ID is another key
    name: str
    actions: tuple[str, ...]
    indexes: tuple[str, ...]

    def body(self) -> dict:
        return {"uid": self.uid, "name": self.name, "actions": list(self.actions), "indexes": list(self.indexes),
                "expiresAt": None}


SEARCH = Key("b1e49a76-3c58-4d2f-8e07-94d0f35a6c22", "megooitadmin search", ("search",), tuple(INDEXES))
INDEXER = Key(
    "5d3f7c1e-8a42-4b6d-9f10-2c7e61b4a901",
    "megooitadmin indexer",
    ("documents.add", "documents.delete", "indexes.create", "indexes.get", "indexes.delete", "indexes.swap",
     "settings.get", "settings.update", "tasks.get", "stats.get"),
    (*INDEXES, *(next_name(name) for name in INDEXES)),
)
KEYS = {"search": SEARCH, "indexer": INDEXER}


def value(master_key: str, key: Key) -> str:
    return hmac.new(master_key.encode(), key.uid.encode(), hashlib.sha256).hexdigest()


def main(arguments: list[str]) -> int:
    master_key = os.environ.get("MEILI_MASTER_KEY")
    if len(arguments) != 1 or arguments[0] not in KEYS:
        print("usage: python -m app.search.keys search|indexer", file=sys.stderr)
        return 2
    if not master_key:
        print("MEILI_MASTER_KEY is not set", file=sys.stderr)
        return 1
    print(value(master_key, KEYS[arguments[0]]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
