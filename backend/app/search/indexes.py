"""The seven indexes of Meilisearch, with their settings. Raise an index's version with any change of its settings or
its documents: the indexer then rebuilds it at its next start. Pure."""

from dataclasses import dataclass

NEXT = "_next"


@dataclass(frozen=True)
class Index:
    name: str
    version: int
    searchable: tuple[str, ...]  # the most important first

    def settings(self) -> dict:
        return {
            "searchableAttributes": list(self.searchable),
            "filterableAttributes": ["type", "readers", "group_ids", "updated_at"],
            "sortableAttributes": ["updated_at"],
        }


INDEXES: dict[str, Index] = {
    index.name: index
    for index in (
        Index("servers", 1, ("title", "address", "tags", "role", "os", "group", "description")),
        Index("kb", 1, ("title", "tags", "servers", "kind", "body")),
        Index("sessions", 1, ("title", "servers", "person", "account", "reason", "first_message")),
        Index("approvals", 1, ("title", "servers", "secret_names", "state", "reason", "commands")),
        Index("secrets", 1, ("title", "env_var", "kind", "description")),
        Index("users", 1, ("title", "email", "role")),
        Index("audit", 1, ("title", "actor", "on_behalf_of", "target", "reason", "command")),
    )
}


def next_name(name: str) -> str:
    return name + NEXT
