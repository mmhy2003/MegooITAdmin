import json
from contextlib import AsyncExitStack
from uuid import UUID, uuid4

from approvals_helpers import approve, as_role, decide, insert_execution, make_approval, make_tool_call
from auth_helpers import add_grant, make_group, make_server, signed_in
from vault_helpers import make_secret

from app.core.db_roles import API_ROLE
from app.executor.files import canonical

ARGUMENTS = {"reason": "Disk is full", "expected_effect": "Frees 2 GB", "undo": "Nothing to undo"}


async def make_proposal(
    user_id: UUID,
    servers: list,
    commands: list[str],
    *,
    risk_class: str = "change",
    kind: str = "command",
    tool: str = "run_command",
    arguments: dict | None = None,
) -> tuple[UUID, dict[tuple[int, str], UUID]]:
    """A tool call of a new agent session of the person, with one approval per step and server. Returns the call's ID
    and the approvals' IDs by (step, server name)."""
    tool_call_id = await make_tool_call(user_id, risk_class)
    await as_role(
        "UPDATE tool_calls SET tool = :tool, arguments = CAST(:arguments AS jsonb) WHERE id = :id",
        {"id": tool_call_id, "tool": tool, "arguments": json.dumps(ARGUMENTS if arguments is None else arguments)},
    )
    rows = {}
    for number, command in enumerate(commands, start=1):
        for server in servers:
            rows[(number, server.name)] = await make_approval(
                tool_call_id, server.id, command, risk_class=risk_class, kind=kind, step=number, server_name=server.name
            )
    return tool_call_id, rows


async def end_call(tool_call_id: UUID, state: str, detail: str | None = None) -> None:
    await as_role(
        "UPDATE tool_calls SET state = :state, detail = :detail, finished_at = now() WHERE id = :id",
        {"id": tool_call_id, "state": state, "detail": detail},
    )


async def session_of(tool_call_id: UUID) -> UUID:
    return await as_role("SELECT session_id FROM tool_calls WHERE id = :id", {"id": tool_call_id})


async def listed(client, **params) -> list[str]:
    response = await client.get("/api/proposals", params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def test_who_may_read_a_proposal(api, clock):
    group = await make_group("production")
    other = await make_group("staging")
    web = await make_server(group.id, "web-1")
    async with AsyncExitStack() as stack:
        sam, sam_client = await stack.enter_async_context(signed_in(api, clock, "sam@example.com"))
        await add_grant(sam.id, group.id, "operator")
        tool_call_id, _ = await make_proposal(sam.id, [web], ["df -h"])
        readers = [sam_client]
        for email, role in [("olive@example.com", "owner"), ("aud@example.com", "auditor")]:
            readers.append((await stack.enter_async_context(signed_in(api, clock, email, role)))[1])
        ada, ada_client = await stack.enter_async_context(signed_in(api, clock, "ada@example.com"))
        await add_grant(ada.id, group.id, "admin")
        readers.append(ada_client)
        otto, otto_client = await stack.enter_async_context(signed_in(api, clock, "otto@example.com"))
        await add_grant(otto.id, group.id, "operator")
        bea, bea_client = await stack.enter_async_context(signed_in(api, clock, "bea@example.com"))
        await add_grant(bea.id, other.id, "admin")

        for client in readers:
            response = await client.get(f"/api/proposals/{tool_call_id}")
            assert response.status_code == 200, response.text
            assert response.json()["id"] == str(tool_call_id)
            assert await listed(client) == [str(tool_call_id)]
        for client in (otto_client, bea_client):
            response = await client.get(f"/api/proposals/{tool_call_id}")
            assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
            assert await listed(client) == []
        missing = await ada_client.get(f"/api/proposals/{uuid4()}")
        assert (missing.status_code, missing.json()) == (404, {"detail": "not_found"})


async def test_a_proposal_reads_with_its_steps_servers_and_the_agents_words(api, clock):
    group = await make_group("production")
    web1, web2 = await make_server(group.id, "web-2"), await make_server(group.id, "Web-1")
    async with signed_in(api, clock, "sam@example.com") as (sam, sam_client):
        await add_grant(sam.id, group.id, "operator")
        tool_call_id, rows = await make_proposal(sam.id, [web1, web2], ["df -h", "du -sh /var"])
        async with signed_in(api, clock, "olive@example.com", "owner") as (_, owner_client):
            read = (await owner_client.get(f"/api/proposals/{tool_call_id}")).json()
            (summary,) = (await owner_client.get("/api/proposals")).json()["items"]
        own = (await sam_client.get(f"/api/proposals/{tool_call_id}")).json()

    assert summary == {
        "id": str(tool_call_id),
        "tool": "run_command",
        "risk_class": "change",
        "server_group_id": str(group.id),
        "server_group_name": "production",
        "servers": ["Web-1", "web-2"],
        "step_count": 2,
        "state": "waiting",
        "created_at": summary["created_at"],
        "approvers": [],
        "reader": read["reader"],
        "expires_at": read["expires_at"],
        "session_person": "sam",
    }
    assert {key: read[key] for key in summary} == summary
    assert (read["reason"], read["expected_effect"], read["undo"]) == ("Disk is full", "Frees 2 GB", "Nothing to undo")
    assert read["agent_session_id"] == str(await session_of(tool_call_id))
    assert (read["own_session"], own["own_session"]) == (False, True)
    assert [step["number"] for step in read["steps"]] == [1, 2]
    first = read["steps"][0]
    assert {key: first[key] for key in ("kind", "command", "file_write", "risk_class", "secret_names", "flags")} == {
        "kind": "command",
        "command": "df -h",
        "file_write": None,
        "risk_class": "change",
        "secret_names": [],
        "flags": [],
    }
    assert first["editable"] is True
    assert [server["server_name"] for server in first["servers"]] == ["Web-1", "web-2"]
    assert first["servers"][0] == {
        "approval_id": str(rows[(1, "Web-1")]),
        "server_id": str(web2.id),
        "server_name": "Web-1",
        "state": "pending",
        "approver": None,
        "second_approver": None,
        "rejected_by": None,
        "reason": None,
        "edited_by": None,
        "expires_at": first["servers"][0]["expires_at"],
        "history": [],
        "execution": None,
    }


async def test_each_state_is_derived_and_filtered(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        made = {}

        made["waiting"], _ = await make_proposal(owner.id, [web], ["true"])

        made["approved"], rows = await make_proposal(owner.id, [web], ["true"])
        await approve(rows[(1, "web-1")], owner.id)

        made["run"], rows = await make_proposal(owner.id, [web], ["true"])
        await approve(rows[(1, "web-1")], owner.id)
        await end_call(made["run"], "run", "completed")

        made["rejected"], rows = await make_proposal(owner.id, [web], ["true"])
        await decide(rows[(1, "web-1")], "rejected", owner.id)
        await end_call(made["rejected"], "rejected", "rejected")

        made["expired"], rows = await make_proposal(owner.id, [web], ["true"])
        await decide(rows[(1, "web-1")], "expired", owner.id)

        expired_call, _ = await make_proposal(owner.id, [web], ["true"])
        await end_call(expired_call, "rejected", "expired")

        made["withdrawn"], _ = await make_proposal(owner.id, [web], ["true"])
        await end_call(made["withdrawn"], "failed", "caller_gone")

        interrupted, _ = await make_proposal(owner.id, [web], ["true"])
        await end_call(interrupted, "failed", "interrupted")

        expected = {state: {str(made[state])} for state in made}
        expected["expired"].add(str(expired_call))
        expected["withdrawn"].add(str(interrupted))
        for state, ids in expected.items():
            for tool_call_id in ids:
                read = await owner_client.get(f"/api/proposals/{tool_call_id}")
                assert read.json()["state"] == state, (state, read.text)
            assert set(await listed(owner_client, state=state)) == ids, state
        approved = (await owner_client.get(f"/api/proposals/{made['approved']}")).json()
        assert approved["approvers"] == ["olive"]
        assert approved["steps"][0]["editable"] is False
        assert approved["steps"][0]["servers"][0]["approver"] == "olive"
        rejected = (await owner_client.get(f"/api/proposals/{made['rejected']}")).json()
        server = rejected["steps"][0]["servers"][0]
        assert (server["state"], server["rejected_by"], server["reason"]) == ("rejected", "olive", "Not now")
        bad = await owner_client.get("/api/proposals", params={"state": "pending"})
        assert bad.status_code == 422


async def test_filters_by_group_and_agent_session(api, clock):
    production, staging = await make_group("production"), await make_group("staging")
    web, db = await make_server(production.id, "web-1"), await make_server(staging.id, "db-1")
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        in_production, _ = await make_proposal(owner.id, [web], ["true"])
        in_staging, _ = await make_proposal(owner.id, [db], ["true"])

        assert await listed(owner_client, server_group_id=str(production.id)) == [str(in_production)]
        assert await listed(owner_client, server_group_id=str(staging.id)) == [str(in_staging)]
        session = await session_of(in_staging)
        assert await listed(owner_client, agent_session_id=str(session)) == [str(in_staging)]
        assert await listed(owner_client, agent_session_id=str(uuid4())) == []


async def test_a_tool_call_without_approvals_is_not_a_proposal(api, clock):
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        tool_call_id = await make_tool_call(owner.id)
        response = await owner_client.get(f"/api/proposals/{tool_call_id}")

        assert response.status_code == 404
        assert await listed(owner_client) == []


async def test_pages_newest_first_before_a_cursor(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        made = [(await make_proposal(owner.id, [web], ["true"]))[0] for _ in range(3)]

        first = (await owner_client.get("/api/proposals", params={"limit": 2})).json()
        assert [item["id"] for item in first["items"]] == [str(made[2]), str(made[1])]
        assert first["next_before"] == first["items"][1]["created_at"]
        second = (await owner_client.get("/api/proposals", params={"limit": 2, "before": first["next_before"]})).json()
        assert ([item["id"] for item in second["items"]], second["next_before"]) == ([str(made[0])], None)
        for limit in (0, 101):
            assert (await owner_client.get("/api/proposals", params={"limit": limit})).status_code == 422


async def test_a_file_write_step_is_shown_as_its_path_and_edits(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    text = canonical("/etc/app.conf", False, edits=[("port = 80", "port = 8080")])
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        tool_call_id, _ = await make_proposal(owner.id, [web], [text], kind="file_write", tool="write_file")
        (step,) = (await owner_client.get(f"/api/proposals/{tool_call_id}")).json()["steps"]

    assert (step["kind"], step["command"], step["editable"]) == ("file_write", None, False)
    assert step["file_write"] == {
        "path": "/etc/app.conf",
        "as_root": False,
        "edits": [{"old": "port = 80", "new": "port = 8080"}],
        "content": None,
    }


async def test_an_edited_step_shows_the_live_row_and_its_history(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "ada@example.com") as (ada, ada_client):
        await add_grant(ada.id, group.id, "admin")
        tool_call_id, rows = await make_proposal(ada.id, [web], ["rm -rf /tmp/cache"])
        first = rows[(1, "web-1")]
        await decide(first, "replaced", ada.id)
        second = await make_approval(
            tool_call_id, web.id, "rm -rf /tmp/cache/old", server_name="web-1", replaces_id=first, edited_by_id=ada.id,
            role=API_ROLE,
        )
        await decide(second, "replaced", ada.id)
        live = await make_approval(
            tool_call_id, web.id, "rm -rf /tmp/cache/old/*", server_name="web-1", replaces_id=second,
            edited_by_id=ada.id, role=API_ROLE,
        )
        read = (await ada_client.get(f"/api/proposals/{tool_call_id}")).json()
        (summary,) = (await ada_client.get("/api/proposals")).json()["items"]

    assert (summary["step_count"], summary["servers"], summary["state"]) == (1, ["web-1"], "waiting")
    (step,) = read["steps"]
    assert step["command"] == "rm -rf /tmp/cache/old/*"
    (server,) = step["servers"]
    assert (server["approval_id"], server["edited_by"]) == (str(live), "ada")
    assert [(past["approval_id"], past["command"], past["edited_by"]) for past in server["history"]] == [
        (str(second), "rm -rf /tmp/cache/old", "ada"),
        (str(first), "rm -rf /tmp/cache", None),
    ]


async def test_an_executions_result_and_output_are_shown(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        tool_call_id, rows = await make_proposal(owner.id, [web], ["df -h"])
        approval_id = rows[(1, "web-1")]
        await approve(approval_id, owner.id)
        execution_id = await insert_execution(server_id=web.id, command="df -h", approval_id=approval_id)
        await as_role(
            "UPDATE executions SET finished_at = now(), exit_status = 0, timed_out = false, output = 'ok',"
            " output_bytes = 2, truncated = false, duration_ms = 12, shell = 'bash' WHERE id = :id",
            {"id": execution_id},
        )
        await end_call(tool_call_id, "run", "completed")
        (step,) = (await owner_client.get(f"/api/proposals/{tool_call_id}")).json()["steps"]

    assert step["servers"][0]["execution"] == {
        "id": str(execution_id),
        "exit_status": 0,
        "timed_out": False,
        "error": None,
        "output": "ok",
        "truncated": False,
        "duration_ms": 12,
    }


async def set_policy(group_id: UUID, destructive_approval: str, own_session_approvals: bool = True) -> None:
    await as_role(
        "UPDATE server_groups SET destructive_approval = :value, own_session_approvals = :own WHERE id = :id",
        {"id": group_id, "value": destructive_approval, "own": own_session_approvals},
    )


async def read(client, tool_call_id: UUID) -> dict:
    response = await client.get(f"/api/proposals/{tool_call_id}")
    assert response.status_code == 200, response.text
    return response.json()


MAY_ALL = {
    "may_approve": True,
    "may_edit": True,
    "may_reject": True,
    "blocked_by": None,
    "approvals_needed": 1,
    "approvals_given": 0,
    "code_needed": False,
}


async def test_the_reader_who_may_decide_a_waiting_change(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with AsyncExitStack() as stack:
        sam, _ = await stack.enter_async_context(signed_in(api, clock, "sam@example.com"))
        await add_grant(sam.id, group.id, "operator")
        tool_call_id, _ = await make_proposal(sam.id, [web], ["systemctl restart nginx"])
        _, owner_client = await stack.enter_async_context(signed_in(api, clock, "olive@example.com", "owner"))
        ada, ada_client = await stack.enter_async_context(signed_in(api, clock, "ada@example.com"))
        await add_grant(ada.id, group.id, "admin")

        assert (await read(owner_client, tool_call_id))["reader"] == MAY_ALL
        assert (await read(ada_client, tool_call_id))["reader"] == MAY_ALL


async def test_the_reader_of_a_destructive_proposal_under_two_approvers_with_codes(api, clock):
    group = await make_group("production")
    await set_policy(group.id, "two_approvers_with_codes")
    web = await make_server(group.id, "web-1")
    async with AsyncExitStack() as stack:
        sam, _ = await stack.enter_async_context(signed_in(api, clock, "sam@example.com"))
        await add_grant(sam.id, group.id, "operator")
        tool_call_id, _ = await make_proposal(sam.id, [web], ["reboot"], risk_class="destructive")
        ada, ada_client = await stack.enter_async_context(signed_in(api, clock, "ada@example.com"))
        await add_grant(ada.id, group.id, "admin")

        reader = (await read(ada_client, tool_call_id))["reader"]
        assert reader == {**MAY_ALL, "approvals_needed": 2, "code_needed": True}
        await as_role(
            "UPDATE approvals SET approver_id = :ada, approved_at = now() WHERE tool_call_id = :id",
            {"id": tool_call_id, "ada": ada.id},
            API_ROLE,
        )
        reader = (await read(ada_client, tool_call_id))["reader"]
        assert reader == {
            **MAY_ALL,
            "may_approve": False,
            "blocked_by": "second_approver_needed",
            "approvals_needed": 2,
            "approvals_given": 1,
            "code_needed": True,
        }


async def test_the_sessions_own_person_who_is_an_operator_may_only_reject(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "sam@example.com") as (sam, sam_client):
        await add_grant(sam.id, group.id, "operator")
        tool_call_id, _ = await make_proposal(sam.id, [web], ["systemctl restart nginx"])

        reader = (await read(sam_client, tool_call_id))["reader"]

    assert reader == {**MAY_ALL, "may_approve": False, "may_edit": False, "blocked_by": "not_an_approver"}


async def test_the_sessions_own_admin_where_own_session_approvals_are_off(api, clock):
    group = await make_group("production")
    await set_policy(group.id, "two_approvers_with_codes", own_session_approvals=False)
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "ada@example.com") as (ada, ada_client):
        await add_grant(ada.id, group.id, "admin")
        tool_call_id, _ = await make_proposal(ada.id, [web], ["systemctl restart nginx"])

        reader = (await read(ada_client, tool_call_id))["reader"]

    assert reader == {**MAY_ALL, "may_approve": False, "blocked_by": "own_session_not_allowed"}


async def test_a_proposal_with_a_removed_server(api, clock):
    group = await make_group("production")
    web, gone = await make_server(group.id, "web-1"), await make_server(group.id, "web-2")
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        tool_call_id, _ = await make_proposal(owner.id, [web, gone], ["systemctl restart nginx"])
        await as_role("DELETE FROM servers WHERE id = :id", {"id": gone.id})

        reader = (await read(owner_client, tool_call_id))["reader"]

    assert reader == {**MAY_ALL, "may_approve": False, "may_edit": False, "blocked_by": "server_removed"}


async def test_a_rejected_proposal_leaves_its_reader_nothing_to_do(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        tool_call_id, rows = await make_proposal(owner.id, [web], ["true"])
        await decide(rows[(1, "web-1")], "rejected", owner.id)
        await end_call(tool_call_id, "rejected", "rejected")

        reader = (await read(owner_client, tool_call_id))["reader"]

    assert reader == {**MAY_ALL, "may_approve": False, "may_edit": False, "may_reject": False}


async def test_a_proposal_expires_with_its_earliest_live_row(api, clock):
    group = await make_group("production")
    web, db = await make_server(group.id, "web-1"), await make_server(group.id, "db-1")
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        tool_call_id, rows = await make_proposal(owner.id, [web, db], ["true"])
        await as_role(
            "UPDATE approvals SET expires_at = expires_at - interval '5 minutes' WHERE id = :id",
            {"id": rows[(1, "db-1")]},
        )

        proposal = await read(owner_client, tool_call_id)

    (step,) = proposal["steps"]
    earliest = min(server["expires_at"] for server in step["servers"])
    assert proposal["expires_at"] == earliest
    assert earliest == next(server["expires_at"] for server in step["servers"] if server["server_name"] == "db-1")


async def test_a_steps_secrets_answer_their_environment_variables(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    await make_secret("DB_Password", group.id, env_var="PGPASSWORD")
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        tool_call_id = await make_tool_call(owner.id)
        await make_approval(tool_call_id, web.id, "psql -c 'select 1'", ["db_password", "missing"], server_name="web-1")

        (step,) = (await read(owner_client, tool_call_id))["steps"]

    assert step["secret_names"] == ["db_password", "missing"]
    assert step["secrets"] == [{"name": "db_password", "env_var": "PGPASSWORD"}, {"name": "missing", "env_var": None}]


async def test_list_items_carry_reader_expires_at_and_session_person(api, clock):
    group = await make_group("production")
    web, db = await make_server(group.id, "web-1"), await make_server(group.id, "db-1")
    async with AsyncExitStack() as stack:
        sam, sam_client = await stack.enter_async_context(signed_in(api, clock, "sam@example.com"))
        await add_grant(sam.id, group.id, "operator")
        tool_call_id, rows = await make_proposal(sam.id, [web, db], ["systemctl restart nginx"])
        await as_role(
            "UPDATE approvals SET expires_at = expires_at - interval '5 minutes' WHERE id = :id",
            {"id": rows[(1, "db-1")]},
        )
        _, owner_client = await stack.enter_async_context(signed_in(api, clock, "olive@example.com", "owner"))
        ada, ada_client = await stack.enter_async_context(signed_in(api, clock, "ada@example.com"))
        await add_grant(ada.id, group.id, "admin")
        _, auditor_client = await stack.enter_async_context(signed_in(api, clock, "aud@example.com", "auditor"))

        for client in (owner_client, ada_client, sam_client, auditor_client):
            (item,) = (await client.get("/api/proposals")).json()["items"]
            proposal = await read(client, tool_call_id)
            assert item["reader"] == proposal["reader"]
            assert item["expires_at"] == proposal["expires_at"]
            assert item["session_person"] == "sam"
        (step,) = proposal["steps"]
        db_row = next(server for server in step["servers"] if server["server_name"] == "db-1")
        assert proposal["expires_at"] == db_row["expires_at"]
        assert (await read(ada_client, tool_call_id))["reader"]["may_approve"] is True
        assert (await read(sam_client, tool_call_id))["reader"]["may_approve"] is False
        assert (await read(auditor_client, tool_call_id))["reader"]["may_approve"] is False


async def test_the_waiting_filter(api, clock):
    group = await make_group("production")
    web = await make_server(group.id, "web-1")
    async with signed_in(api, clock, "olive@example.com", "owner") as (owner, owner_client):
        waiting, _ = await make_proposal(owner.id, [web], ["true"])
        rejected, rows = await make_proposal(owner.id, [web], ["true"])
        await decide(rows[(1, "web-1")], "rejected", owner.id)
        await end_call(rejected, "rejected", "rejected")
        withdrawn, _ = await make_proposal(owner.id, [web], ["true"])
        await end_call(withdrawn, "failed", "caller_gone")

        assert await listed(owner_client, waiting="true") == [str(waiting)]
        assert await listed(owner_client, waiting="false") == [str(withdrawn), str(rejected)]
        assert await listed(owner_client) == [str(withdrawn), str(rejected), str(waiting)]
