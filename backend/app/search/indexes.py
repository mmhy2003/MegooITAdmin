"""The seven indexes of Meilisearch, with their settings. Raise an index's version with any change of its settings or
its documents: the indexer then rebuilds it at its next start. Pure."""

from dataclasses import dataclass

NEXT = "_next"


@dataclass(frozen=True)
class Index:
    name: str
    version: int
    searchable: tuple[str, ...]  # the most important first
    tagged: bool = False  # its documents have tags to filter by
    weight: float = 1.0  # moves its results up or down in a search of several indexes; no rebuild needed

    def settings(self) -> dict:
        tags = ["tags"] if self.tagged else []
        return {
            "searchableAttributes": list(self.searchable),
            "filterableAttributes": ["type", "readers", "group_ids", "updated_at", *tags],
            "sortableAttributes": ["updated_at"],
        }


INDEXES: dict[str, Index] = {
    index.name: index
    for index in (
        Index("servers", 2, ("title", "address", "tags", "role", "os", "group", "description"), tagged=True),
        Index("kb", 2, ("title", "tags", "servers", "kind", "body"), tagged=True),
        Index("sessions", 1, ("title", "servers", "person", "account", "reason", "first_message")),
        Index("approvals", 1, ("title", "servers", "secret_names", "state", "reason", "commands")),
        Index("secrets", 1, ("title", "env_var", "kind", "description")),
        Index("users", 1, ("title", "email", "role")),
        # Almost everything done to a server writes an event that names it: events must not crowd out the rest.
        Index("audit", 1, ("title", "actor", "on_behalf_of", "target", "reason", "command"), weight=0.5),
    )
}

# The index that holds each type of document.
INDEX_OF: dict[str, str] = {
    "server": "servers",
    "server_group": "servers",
    "kb_entry": "kb",
    "agent_session": "sessions",
    "remote_session": "sessions",
    "proposal": "approvals",
    "secret": "secrets",
    "user": "users",
    "audit_event": "audit",
}


def next_name(name: str) -> str:
    return name + NEXT
