"""Who may find a document. Each document carries a reader list; a person counts as a set of tokens (tokens_of), and
finds the documents whose list holds one of them. The lists follow the pages' own rules: a rule changes there and here
together (tests/indexer/test_readers_match_pages.py). Pure."""

from uuid import UUID

from app.access.permissions import Access, GroupRole, Permission, PlatformRole
from app.search.indexes import INDEXES

EVERYONE, PLATFORM, OWNER = "everyone", "platform", "owner"


def user(user_id: UUID | str) -> str:
    return f"user:{user_id}"


def group(group_id: UUID | str) -> str:
    return f"group:{group_id}"


def group_admin(group_id: UUID | str) -> str:
    return f"group_admin:{group_id}"


def secret_manager(group_id: UUID | str) -> str:
    return f"secret_manager:{group_id}"


def tokens_of(access: Access) -> list[str]:
    tokens = [EVERYONE, user(access.user_id)]
    if access.platform_role == PlatformRole.OWNER:
        return [*tokens, PLATFORM, OWNER]
    if access.platform_role is not None:
        return [*tokens, PLATFORM]
    for group_id, grant in access.groups.items():
        tokens.append(group(group_id))
        if grant.role == GroupRole.ADMIN:
            tokens.append(group_admin(group_id))
        if Permission.MANAGE_SECRETS in grant.permissions:
            tokens.append(secret_manager(group_id))
    return tokens


def indexes_of(access: Access) -> list[str]:
    """The indexes that may hold something for the person: only Owners find people, and only those who manage secrets
    find secrets. The reader lists still decide about each document."""
    left_out = set()
    if not access.is_owner:
        left_out.add("users")
        if not any(access.allows(Permission.MANAGE_SECRETS, group_id) for group_id in access.groups):
            left_out.add("secrets")
    return [name for name in INDEXES if name not in left_out]


def of_group(group_id: UUID) -> list[str]:
    """A server, or a server group itself."""
    return [PLATFORM, group(group_id)]


def of_kb_entry(is_summary: bool, group_id: UUID | None, reader_id: UUID | None) -> list[str]:
    if is_summary:
        return [PLATFORM] if reader_id is None else [PLATFORM, user(reader_id)]
    return [EVERYONE] if group_id is None else of_group(group_id)


def of_agent_session(person_id: UUID) -> list[str]:
    return [PLATFORM, user(person_id)]


def of_remote_session() -> list[str]:
    return [PLATFORM]


def of_proposal(group_ids: set[UUID], person_id: UUID) -> list[str]:
    return [PLATFORM, user(person_id), *sorted(group_admin(g) for g in group_ids)]


def of_secret(group_id: UUID | None) -> list[str]:
    return [OWNER] if group_id is None else [OWNER, secret_manager(group_id)]


def of_user() -> list[str]:
    return [OWNER]


def of_audit_event(
    actor_type: str, actor_id: str | None, on_behalf_of_id: str | None,
    context: dict, target_type: str | None, target_id: str | None,
) -> list[str]:
    people = {actor_id if actor_type == "human" else None, on_behalf_of_id} - {None}
    groups = {context.get("server_group_id"), target_id if target_type == "server_group" else None} - {None}
    return [PLATFORM, *sorted(user(p) for p in people), *sorted(group_admin(g) for g in groups)]
