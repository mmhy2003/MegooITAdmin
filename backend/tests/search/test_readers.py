"""Who may find a document: the tokens a person counts as, and the reader list of each type of document. That the
lists give what the pages show is proven against the pages themselves (tests/indexer/test_readers_match_pages.py)."""

from types import MappingProxyType
from uuid import UUID

import pytest

from app.access.permissions import USUAL, Access, GroupGrant, GroupRole, Permission, PlatformRole
from app.search import readers
from app.search.indexes import INDEXES

PERSON = UUID("00000000-0000-0000-0000-00000000000a")
OTHER = UUID("00000000-0000-0000-0000-00000000000b")
STAGING = UUID("00000000-0000-0000-0000-000000000001")
PRODUCTION = UUID("00000000-0000-0000-0000-000000000002")

ADMIN = GroupGrant(GroupRole.ADMIN, USUAL[GroupRole.ADMIN])
ADMIN_WITHOUT_SECRETS = GroupGrant(GroupRole.ADMIN, USUAL[GroupRole.ADMIN] - {Permission.MANAGE_SECRETS})
OPERATOR = GroupGrant(GroupRole.OPERATOR, USUAL[GroupRole.OPERATOR])


def access_of(platform_role: PlatformRole | None = None, groups: dict[UUID, GroupGrant] | None = None) -> Access:
    return Access(user_id=PERSON, platform_role=platform_role, groups=MappingProxyType(groups or {}))


def tokens(platform_role: PlatformRole | None = None, groups: dict[UUID, GroupGrant] | None = None) -> list[str]:
    """The tokens of PERSON with these roles, sorted: their order means nothing."""
    return sorted(readers.tokens_of(access_of(platform_role, groups)))


def left_out(platform_role: PlatformRole | None = None, groups: dict[UUID, GroupGrant] | None = None) -> set[str]:
    """The indexes PERSON does not use with these roles."""
    used = readers.indexes_of(access_of(platform_role, groups))
    assert len(used) == len(set(used)) and set(used) <= set(INDEXES)
    return set(INDEXES) - set(used)


def test_an_owner_counts_as_platform_and_owner():
    assert tokens(PlatformRole.OWNER) == ["everyone", "owner", "platform", f"user:{PERSON}"]


def test_an_auditor_counts_as_platform_and_not_as_owner():
    assert tokens(PlatformRole.AUDITOR) == ["everyone", "platform", f"user:{PERSON}"]


def test_an_auditor_with_a_group_role_gets_nothing_from_the_group():
    # Access.allows() refuses an Auditor whatever the grant says, so its secrets must not be found either.
    assert tokens(PlatformRole.AUDITOR, {STAGING: ADMIN}) == ["everyone", "platform", f"user:{PERSON}"]


def test_an_admin_counts_as_the_groups_member_admin_and_secret_manager():
    assert tokens(groups={STAGING: ADMIN}) == [
        "everyone",
        f"group:{STAGING}",
        f"group_admin:{STAGING}",
        f"secret_manager:{STAGING}",
        f"user:{PERSON}",
    ]


def test_an_admin_without_manage_secrets_is_no_secret_manager():
    assert tokens(groups={STAGING: ADMIN_WITHOUT_SECRETS}) == [
        "everyone",
        f"group:{STAGING}",
        f"group_admin:{STAGING}",
        f"user:{PERSON}",
    ]


def test_an_operator_counts_as_the_groups_member_only():
    assert tokens(groups={STAGING: OPERATOR}) == ["everyone", f"group:{STAGING}", f"user:{PERSON}"]


def test_each_group_gives_the_tokens_of_its_own_role():
    assert tokens(groups={STAGING: ADMIN, PRODUCTION: OPERATOR}) == [
        "everyone",
        f"group:{STAGING}",
        f"group:{PRODUCTION}",
        f"group_admin:{STAGING}",
        f"secret_manager:{STAGING}",
        f"user:{PERSON}",
    ]


def test_a_person_without_a_group_counts_as_everyone_and_themselves():
    assert tokens() == ["everyone", f"user:{PERSON}"]


def test_an_owner_uses_every_index():
    assert left_out(PlatformRole.OWNER) == set()


@pytest.mark.parametrize("groups", [{}, {STAGING: ADMIN}], ids=["no group", "a group role"])
def test_an_auditor_uses_neither_users_nor_secrets_whatever_a_group_role_says(groups):
    assert left_out(PlatformRole.AUDITOR, groups) == {"users", "secrets"}


def test_an_admin_uses_every_index_but_users():
    assert left_out(groups={STAGING: ADMIN}) == {"users"}


@pytest.mark.parametrize(
    "groups",
    [{STAGING: ADMIN_WITHOUT_SECRETS}, {STAGING: OPERATOR}, {}],
    ids=["an admin without manage secrets", "an operator", "no group"],
)
def test_who_manages_no_secrets_uses_neither_users_nor_secrets(groups):
    assert left_out(groups=groups) == {"users", "secrets"}


@pytest.mark.parametrize("groups", [{STAGING: ADMIN, PRODUCTION: OPERATOR}, {PRODUCTION: OPERATOR, STAGING: ADMIN}])
def test_managing_the_secrets_of_one_group_is_enough_to_use_secrets(groups):
    assert left_out(groups=groups) == {"users"}


def test_a_server_and_a_group_are_found_by_those_who_see_the_group():
    assert readers.of_group(STAGING) == ["platform", f"group:{STAGING}"]


def test_a_groups_entry_is_found_by_those_who_see_the_group():
    assert readers.of_kb_entry(False, STAGING, None) == ["platform", f"group:{STAGING}"]


def test_a_platform_entry_is_found_by_everyone():
    assert readers.of_kb_entry(False, None, None) == ["everyone"]


def test_a_session_summary_is_found_by_its_reader_and_never_by_the_group():
    assert readers.of_kb_entry(True, STAGING, PERSON) == ["platform", f"user:{PERSON}"]


def test_a_summary_without_a_reader_is_found_by_platform_roles_only():
    assert readers.of_kb_entry(True, None, None) == ["platform"]
    assert readers.of_kb_entry(True, STAGING, None) == ["platform"]


def test_an_agent_session_is_found_by_its_person():
    assert readers.of_agent_session(PERSON) == ["platform", f"user:{PERSON}"]


def test_a_remote_session_is_found_by_platform_roles_only():
    assert readers.of_remote_session() == ["platform"]


def test_a_proposal_is_found_by_the_sessions_person_and_the_admins_of_its_groups():
    assert readers.of_proposal({PRODUCTION, STAGING}, PERSON) == [
        "platform",
        f"user:{PERSON}",
        f"group_admin:{STAGING}",
        f"group_admin:{PRODUCTION}",
    ]
    assert readers.of_proposal(set(), PERSON) == ["platform", f"user:{PERSON}"]


def test_a_secret_is_found_by_owners_and_the_groups_secret_managers():
    assert readers.of_secret(STAGING) == ["owner", f"secret_manager:{STAGING}"]


def test_a_platform_secret_and_a_user_are_found_by_owners_only():
    assert readers.of_secret(None) == ["owner"]
    assert readers.of_user() == ["owner"]


def event(
    actor_type: str = "human",
    actor_id: str | None = str(PERSON),
    on_behalf_of_id: str | None = None,
    context: dict | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
) -> list[str]:
    return readers.of_audit_event(actor_type, actor_id, on_behalf_of_id, context or {}, target_type, target_id)


def test_an_event_is_found_by_the_person_who_did_it():
    assert event() == ["platform", f"user:{PERSON}"]


def test_an_agents_event_is_found_by_the_person_it_worked_for():
    assert event("agent", "profile-1", str(PERSON)) == ["platform", f"user:{PERSON}"]


def test_an_event_of_one_person_for_another_is_found_by_both():
    assert event(on_behalf_of_id=str(OTHER)) == ["platform", f"user:{PERSON}", f"user:{OTHER}"]


def test_a_person_acting_for_themselves_is_named_once():
    assert event(on_behalf_of_id=str(PERSON)) == ["platform", f"user:{PERSON}"]


@pytest.mark.parametrize("actor_type", ["system", "agent"])
def test_the_id_of_an_actor_that_is_no_person_is_no_reader(actor_type):
    assert event(actor_type, str(PERSON)) == ["platform"]


def test_an_event_without_an_actor_id_is_found_by_platform_roles_only():
    assert event(actor_id=None) == ["platform"]


def test_an_event_in_a_group_is_found_by_the_groups_admins():
    context = {"server_group_id": str(STAGING), "server_id": str(OTHER)}
    assert event("system", None, context=context) == ["platform", f"group_admin:{STAGING}"]


def test_an_event_on_a_server_group_is_found_by_that_groups_admins():
    assert event("system", None, target_type="server_group", target_id=str(STAGING)) == [
        "platform",
        f"group_admin:{STAGING}",
    ]


def test_an_event_that_names_its_group_twice_lists_its_admins_once():
    context = {"server_group_id": str(STAGING)}
    assert event("system", None, context=context, target_type="server_group", target_id=str(STAGING)) == [
        "platform",
        f"group_admin:{STAGING}",
    ]


def test_the_id_of_another_kind_of_target_is_no_group():
    assert event("system", None, target_type="server", target_id=str(STAGING)) == ["platform"]
