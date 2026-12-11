from uuid import UUID, uuid4

from agents_helpers import make_profile, profile_body
from auth_helpers import add_grant, events, make_group, signed_in
from conftest import owner_session
from model_stub import ModelStub
from sqlalchemy import select, text
from vault_door_helpers import forget_master_key, open_column, refusing_door

from app.agents.models import AgentProfile, AgentSession, ServerGroupAgentProfile
from app.vault.crypto import is_sealed_blob
from app.vault.door import use_door

URL = "/api/agent-profiles"
KEY = "sk-or-agent-key-0123456789"


async def saved(profile_id: UUID | str) -> AgentProfile | None:
    async with owner_session() as session:
        return await session.scalar(select(AgentProfile).where(AgentProfile.id == UUID(str(profile_id))))


async def saved_key(profile_id: UUID | str) -> str | None:
    row = await saved(profile_id)
    return None if row.api_key is None else open_column("agent-key", row.id, row.api_key).decode()


async def test_create_answers_the_defaults_and_no_key(api, clock):
    body = {"name": "Claude", "model": "openrouter/anthropic/claude-sonnet-4.5"}
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.post(URL, json=body)
        listed = await client.get(URL)

    assert response.status_code == 201, response.text
    out = response.json()
    assert {key: out[key] for key in out if key not in ("id", "created_at", "updated_at")} == {
        "name": "Claude",
        "backend": "litellm",
        "model": "openrouter/anthropic/claude-sonnet-4.5",
        "api_base": None,
        "key_set": False,
        "key_changed_at": None,
        "system_instructions": None,
        "timeout_seconds": 600,
        "max_commands": 20,
        "token_budget": 2_000_000,
        "groups_allowed": 0,
        "groups_total": 0,
    }
    assert listed.json() == [out]
    row = await saved(out["id"])
    assert (row.api_key, row.key_changed_at) == (None, None)
    (created,) = await events("agent_profile.created")
    assert (created.target_type, created.target_id, created.target_name) == ("agent_profile", out["id"], "Claude")
    assert created.result_detail == {"key": "none"}


async def test_a_key_is_sealed_to_the_profile_and_never_answered(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.post(URL, json=profile_body(api_key=KEY))
        listed = await client.get(URL)

    assert response.status_code == 201, response.text
    assert response.json()["key_set"] is True and response.json()["key_changed_at"] is not None
    row = await saved(response.json()["id"])
    assert is_sealed_blob(row.api_key) and KEY.encode() not in row.api_key
    assert open_column("agent-key", row.id, row.api_key) == KEY.encode()
    assert row.key_changed_at is not None
    for answer in (response, listed):
        assert KEY not in answer.text
    (created,) = await events("agent_profile.created")
    assert created.result_detail == {"key": "set"}
    assert KEY not in str(created.change) + str(created.result_detail)


async def test_put_keeps_replaces_or_removes_the_key(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        created = (await client.post(URL, json=profile_body(api_key=KEY))).json()
        url = f"{URL}/{created['id']}"
        first_changed_at = (await saved(created["id"])).key_changed_at
        kept = await client.put(url, json=profile_body(model="openai/gpt-4o-mini"))
        kept_key, kept_changed_at = await saved_key(created["id"]), (await saved(created["id"])).key_changed_at
        replaced = await client.put(url, json=profile_body(model="openai/gpt-4o-mini", api_key="sk-new-one"))
        replaced_key = await saved_key(created["id"])
        removed = await client.put(url, json=profile_body(model="openai/gpt-4o-mini", api_key=""))

    assert kept.status_code == 200, kept.text
    assert (kept.json()["key_set"], kept.json()["model"], kept_key) == (True, "openai/gpt-4o-mini", KEY)
    assert kept_changed_at == first_changed_at
    assert replaced_key == "sk-new-one" and replaced.json()["key_set"] is True
    assert (removed.json()["key_set"], removed.json()["key_changed_at"]) == (False, None)
    row = await saved(created["id"])
    assert (row.api_key, row.key_changed_at) == (None, None)
    assert removed.json()["updated_at"] > created["updated_at"]
    for answer in (kept, replaced, removed):
        assert KEY not in answer.text and "sk-new-one" not in answer.text
    changed = await events("agent_profile.changed")
    assert [e.result_detail for e in changed] == [{"key": "kept"}, {"key": "replaced"}, {"key": "removed"}]
    assert changed[0].change == {
        "model": {"before": "openrouter/anthropic/claude-sonnet-4.5", "after": "openai/gpt-4o-mini"}
    }
    assert changed[1].change is None and changed[2].change is None
    assert (changed[0].target_type, changed[0].target_id) == ("agent_profile", created["id"])
    for event in changed:
        assert KEY not in str(event.change) and "sk-new-one" not in str(event.change)


async def test_put_of_an_unknown_profile_is_404(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        changed = await client.put(f"{URL}/{uuid4()}", json=profile_body())
        deleted = await client.delete(f"{URL}/{uuid4()}")

    assert [(r.status_code, r.json()) for r in (changed, deleted)] == [(404, {"detail": "not_found"})] * 2


async def test_the_body_is_checked(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        acp = await client.post(URL, json=profile_body(backend="acp"))
        ftp = await client.post(URL, json=profile_body(api_base="ftp://x"))
        blank_name = await client.post(URL, json=profile_body(name="  "))
        blank_model = await client.post(URL, json=profile_body(model=" "))
        zero = await client.post(URL, json=profile_body(max_commands=0))
        no_limits = await client.post(
            URL,
            json=profile_body(
                timeout_seconds=None, max_commands=None, token_budget=None, system_instructions="  ", api_base=" "
            ),
        )

    assert [r.status_code for r in (acp, ftp, blank_name, blank_model, zero)] == [422] * 5
    assert no_limits.status_code == 201, no_limits.text
    out = no_limits.json()
    assert [out[key] for key in ("timeout_seconds", "max_commands", "token_budget")] == [None, None, None]
    assert (out["system_instructions"], out["api_base"]) == (None, None)
    row = await saved(out["id"])
    assert (row.timeout_seconds, row.max_commands, row.token_budget) == (None, None, None)
    assert len(await events("agent_profile.created")) == 1


async def test_a_name_taken_without_regard_to_case_is_409(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        first = await client.post(URL, json=profile_body(name="name"))
        second = await client.post(URL, json=profile_body(name="NAME"))
        other = await client.post(URL, json=profile_body(name="other"))
        renamed = await client.put(f"{URL}/{other.json()['id']}", json=profile_body(name="Name"))

    assert first.status_code == 201, first.text
    assert [(r.status_code, r.json()) for r in (second, renamed)] == [(409, {"detail": "name_taken"})] * 2
    assert len(await events("agent_profile.created")) == 2
    assert await events("agent_profile.changed") == []


async def test_the_list_is_ordered_by_name_without_regard_to_case(api, clock):
    for name in ("beta", "Alpha", "gamma"):
        await make_profile(name)
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.get(URL)

    assert [p["name"] for p in response.json()] == ["Alpha", "beta", "gamma"]


async def test_delete_keeps_the_sessions_that_used_the_profile(api, clock):
    profile_id = await make_profile("doomed")
    async with signed_in(api, clock, "owner@example.com", "owner") as (owner, client):
        async with owner_session() as session:
            session_id = await session.scalar(
                text(
                    "INSERT INTO agent_sessions (id, user_id, agent_profile_id, profile_name, backend, model)"
                    " VALUES (gen_random_uuid(), :user, :profile, 'doomed', 'litellm', 'openai/megoo-stub') RETURNING id"
                ),
                {"user": owner.id, "profile": profile_id},
            )
            await session.commit()
        response = await client.delete(f"{URL}/{profile_id}")
        listed = await client.get(URL)

    assert response.status_code == 204, response.text
    assert listed.json() == []
    assert await saved(profile_id) is None
    async with owner_session() as session:
        kept = await session.scalar(select(AgentSession).where(AgentSession.id == session_id))
    assert (kept.agent_profile_id, kept.profile_name) == (None, "doomed")
    (deleted,) = await events("agent_profile.deleted")
    assert (deleted.actor_id, deleted.target_type, deleted.target_id, deleted.target_name) == (
        str(owner.id),
        "agent_profile",
        str(profile_id),
        "doomed",
    )


async def test_groups_allowed_counts_the_groups_open_to_the_profile(api, clock):
    profile_id = await make_profile("counted")
    other_id = await make_profile("listed one")
    await make_group("staging")
    production = await make_group("production")
    async with owner_session() as session:
        await session.execute(
            text("UPDATE server_groups SET agent_profile_rule = 'listed' WHERE id = :id"), {"id": production.id}
        )
        session.add(ServerGroupAgentProfile(server_group_id=production.id, agent_profile_id=other_id))
        await session.commit()
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.get(URL)

    counts = {p["id"]: (p["groups_allowed"], p["groups_total"]) for p in response.json()}
    assert counts == {str(profile_id): (1, 2), str(other_id): (2, 2)}


async def test_others_get_403(api, clock):
    profile_id = await make_profile("guarded")
    group = await make_group("staging")
    async with (
        signed_in(api, clock, "ada@example.com") as (ada, admin_client),
        signed_in(api, clock, "otto@example.com") as (otto, operator_client),
    ):
        await add_grant(ada.id, group.id, "admin")
        await add_grant(otto.id, group.id, "operator")
        answers = []
        for client in (admin_client, operator_client):
            answers += [
                await client.get(URL),
                await client.post(URL, json=profile_body()),
                await client.put(f"{URL}/{profile_id}", json=profile_body()),
                await client.delete(f"{URL}/{profile_id}"),
            ]

    assert [(r.status_code, r.json()) for r in answers] == [(403, {"detail": "forbidden"})] * 8
    assert (await saved(profile_id)).name == "guarded"
    assert [e for action in ("created", "changed", "deleted") for e in await events(f"agent_profile.{action}")] == []


async def test_a_key_without_a_master_key_is_503_vault_not_ready(api, clock):
    profile_id = await make_profile("keyless")
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        await forget_master_key()
        created = await client.post(URL, json=profile_body(api_key=KEY))
        changed = await client.put(f"{URL}/{profile_id}", json=profile_body(api_key=KEY))

    assert [(r.status_code, r.json()) for r in (created, changed)] == [(503, {"detail": "vault_not_ready"})] * 2
    assert (await saved(profile_id)).api_key is None
    async with owner_session() as session:
        assert await session.scalar(select(AgentProfile.id).where(AgentProfile.name != "keyless")) is None
    assert [e for action in ("created", "changed") for e in await events(f"agent_profile.{action}")] == []


async def test_the_test_asks_the_model_to_call_report_ready(api, clock):
    async with ModelStub() as stub:
        stub.script = [{"tool_calls": [{"name": "report_ready", "arguments": {}}]}]
        profile_id = await make_profile("tested", api_base=stub.url, key=KEY)
        async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
            response = await client.post(f"{URL}/{profile_id}/test")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["ok"], body["reason"]) == (True, None)
    assert isinstance(body["ms"], int) and body["ms"] >= 0
    (asked,) = stub.requests
    assert asked["authorization"] == "Bearer " + KEY
    assert [tool["function"]["name"] for tool in asked["body"]["tools"]] == ["report_ready"]
    assert asked["body"]["messages"] == [{"role": "user", "content": "Call the report_ready tool once."}]
    (tested,) = await events("agent_profile.tested")
    assert tested.result == "success"
    assert (tested.target_type, tested.target_id, tested.target_name) == ("agent_profile", str(profile_id), "tested")
    assert tested.result_detail == {"ok": True, "reason": None, "ms": body["ms"]}
    assert KEY not in response.text + str(tested.result_detail)


async def test_a_text_reply_is_no_tool_call(api, clock):
    async with ModelStub() as stub:
        stub.script = [{"text": "I am ready."}]
        profile_id = await make_profile("talker", api_base=stub.url, key=KEY)
        async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
            response = await client.post(f"{URL}/{profile_id}/test")

    assert (response.json()["ok"], response.json()["reason"]) == (False, "no_tool_call")
    (tested,) = await events("agent_profile.tested")
    assert tested.result == "failure"
    assert tested.result_detail == {"ok": False, "reason": "no_tool_call", "ms": response.json()["ms"]}


async def test_a_refused_key_is_key_refused(api, clock):
    async with ModelStub() as stub:
        stub.status = 401
        profile_id = await make_profile("refused", api_base=stub.url, key=KEY)
        async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
            response = await client.post(f"{URL}/{profile_id}/test")

    assert (response.json()["ok"], response.json()["reason"]) == (False, "key_refused")
    assert len(stub.requests) == 1  # no retries
    (tested,) = await events("agent_profile.tested")
    assert tested.result == "failure"


async def test_a_vault_door_that_is_down_is_vault_unavailable(api, clock):
    async with ModelStub() as stub:
        profile_id = await make_profile("doorless", api_base=stub.url, key=KEY)
        async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
            use_door(refusing_door())
            response = await client.post(f"{URL}/{profile_id}/test")

    assert (response.json()["ok"], response.json()["reason"]) == (False, "vault_unavailable")
    assert stub.requests == []
    (tested,) = await events("agent_profile.tested")
    assert tested.result_detail["reason"] == "vault_unavailable"


async def test_without_a_saved_key_the_door_is_not_asked(api, clock):
    # LiteLLM's openai provider sends no request without a key; hosted_vllm does, with its own stand-in for one.
    async with ModelStub() as stub:
        stub.script = [{"tool_calls": [{"name": "report_ready", "arguments": {}}]}]
        profile_id = await make_profile("keyless", model="hosted_vllm/megoo-stub", api_base=stub.url)
        async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
            use_door(refusing_door())
            response = await client.post(f"{URL}/{profile_id}/test")

    assert (response.json()["ok"], response.json()["reason"]) == (True, None)
    (asked,) = stub.requests
    assert asked["authorization"] in (None, "Bearer fake-api-key")


async def test_the_test_of_an_unknown_profile_is_404(api, clock):
    async with signed_in(api, clock, "owner@example.com", "owner") as (_, client):
        response = await client.post(f"{URL}/{uuid4()}/test")

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert await events("agent_profile.tested") == []


async def test_an_admin_may_not_test_a_profile(api, clock):
    async with ModelStub() as stub:
        profile_id = await make_profile("guarded", api_base=stub.url)
        group = await make_group("staging")
        async with signed_in(api, clock, "ada@example.com") as (ada, client):
            await add_grant(ada.id, group.id, "admin")
            response = await client.post(f"{URL}/{profile_id}/test")

    assert (response.status_code, response.json()) == (403, {"detail": "forbidden"})
    assert stub.requests == []
    assert await events("agent_profile.tested") == []
