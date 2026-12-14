from uuid import UUID

import pytest
from approvals_helpers import as_role, decide, make_approval, make_tool_call
from auth_helpers import add_grant, make_group, make_server, make_user

from app.access.deps import load_access
from app.approvals import views
from app.auth.models import User
from app.core.db import SessionLocal
from app.core.db_roles import API_ROLE

pytestmark = pytest.mark.usefixtures("clean_auth")


async def person(email: str, platform_role: str | None = None) -> UUID:
    user, _ = await make_user(email=email, name=email.split("@")[0], platform_role=platform_role, enrolled=False)
    return user.id


async def state_of(user_id: UUID) -> views.InboxState:
    """The person's inbox state, with their access loaded as a signed-in request loads it."""
    async with SessionLocal() as db:
        access = await load_access(db, await db.get(User, user_id))
        return await views.inbox_state(db, access)


async def propose(user_id: UUID, servers: list, *, risk_class: str = "change", expires_in: str = "15 minutes") -> UUID:
    """A waiting proposal of a new agent session of the person, with one approval per server."""
    tool_call_id = await make_tool_call(user_id, risk_class)
    for server in servers:
        await make_approval(
            tool_call_id,
            server.id,
            "systemctl restart nginx",
            risk_class=risk_class,
            server_name=server.name,
            expires_in=expires_in,
        )
    return tool_call_id


async def set_policy(group_id: UUID, destructive_approval: str, own_session_approvals: bool = True) -> None:
    await as_role(
        "UPDATE server_groups SET destructive_approval = :value, own_session_approvals = :own WHERE id = :id",
        {"id": group_id, "value": destructive_approval, "own": own_session_approvals},
    )


async def test_the_owner_and_an_admin_count_what_they_can_approve_now():
    group, other = await make_group("production"), await make_group("staging")
    web = await make_server(group.id, "web-1")
    sam, owner, ada, bea = (
        await person("sam@example.com"),
        await person("olive@example.com", "owner"),
        await person("ada@example.com"),
        await person("bea@example.com"),
    )
    await add_grant(sam, group.id, "operator")
    await add_grant(ada, group.id, "admin")
    await add_grant(bea, other.id, "admin")
    await propose(sam, [web])

    assert [(await state_of(user)).count for user in (owner, ada, bea)] == [1, 1, 0]


async def test_auditors_and_operators_count_nothing():
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    sam, auditor = await person("sam@example.com"), await person("aud@example.com", "auditor")
    await add_grant(sam, group.id, "operator")
    before = {user: (await state_of(user)).stamp for user in (sam, auditor)}

    await propose(sam, [web])

    for user in (sam, auditor):
        after = await state_of(user)
        assert after.count == 0
        assert after.stamp != before[user]


async def test_an_own_session_proposal_is_not_counted_where_the_group_forbids_it():
    group = await make_group("production")
    await set_policy(group.id, "two_approvers_with_codes", own_session_approvals=False)
    web = await make_server(group.id, "web-1")
    ada, owner = await person("ada@example.com"), await person("olive@example.com", "owner")
    await add_grant(ada, group.id, "admin")
    await propose(ada, [web])

    assert ((await state_of(ada)).count, (await state_of(owner)).count) == (0, 1)


async def test_a_first_of_two_approvals_drops_the_number_and_changes_the_stamp():
    group = await make_group("production")
    await set_policy(group.id, "two_approvers")
    web = await make_server(group.id, "web-1")
    sam, ada, bob = await person("sam@example.com"), await person("ada@example.com"), await person("bob@example.com")
    await add_grant(sam, group.id, "operator")
    await add_grant(ada, group.id, "admin")
    await add_grant(bob, group.id, "admin")
    tool_call_id = await propose(sam, [web], risk_class="destructive")
    before = {user: await state_of(user) for user in (ada, bob)}
    assert [state.count for state in before.values()] == [1, 1]

    # A first of two approvals writes the approver and leaves the row pending, as service.approve does.
    await as_role(
        "UPDATE approvals SET approver_id = :ada, approved_at = now() WHERE tool_call_id = :id",
        {"id": tool_call_id, "ada": ada},
        API_ROLE,
    )

    after = {user: await state_of(user) for user in (ada, bob)}
    assert [state.count for state in after.values()] == [0, 1]
    assert after[ada].stamp != before[ada].stamp
    assert after[bob].stamp != before[bob].stamp


async def test_a_lapsed_proposal_is_left_out():
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    owner = await person("olive@example.com", "owner")
    empty = await state_of(owner)

    await propose(owner, [web], expires_in="-1 minute")

    assert await state_of(owner) == empty


async def test_a_removed_server_is_not_counted():
    group = await make_group("production")
    web, gone = await make_server(group.id, "web-1"), await make_server(group.id, "web-2")
    owner = await person("olive@example.com", "owner")
    await propose(owner, [web, gone])
    assert (await state_of(owner)).count == 1

    await as_role("DELETE FROM servers WHERE id = :id", {"id": gone.id})

    assert (await state_of(owner)).count == 0


async def test_next_expiry_is_the_earliest():
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    owner = await person("olive@example.com", "owner")
    assert (await state_of(owner)).next_expiry is None
    await propose(owner, [web], expires_in="10 minutes")
    soon = await propose(owner, [web], expires_in="5 minutes")
    await propose(owner, [web], expires_in="-1 minute")

    earliest = await as_role("SELECT min(expires_at) FROM approvals WHERE tool_call_id = :id", {"id": soon})
    assert (await state_of(owner)).next_expiry == earliest


async def test_the_stamp_changes_when_a_proposal_leaves_waiting_and_stays_otherwise():
    group, other = await make_group("production"), await make_group("staging")
    web, db = await make_server(group.id, "web-1"), await make_server(other.id, "db-1")
    owner, ada = await person("olive@example.com", "owner"), await person("ada@example.com")
    await add_grant(ada, group.id, "admin")
    empty = await state_of(ada)
    waiting = await propose(owner, [web])
    first = await state_of(ada)
    assert first.stamp != empty.stamp
    assert await state_of(ada) == first

    # A proposal of a group Ada does not manage changes nothing for her; one of hers that leaves waiting does.
    await propose(owner, [db])
    assert await state_of(ada) == first

    row = await as_role("SELECT id FROM approvals WHERE tool_call_id = :id", {"id": waiting})
    await decide(row, "rejected", owner)
    assert (await state_of(ada)).stamp == empty.stamp
