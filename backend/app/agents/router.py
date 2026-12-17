"""The routes under /api/agent-profiles: the Owner lists, creates, changes, deletes and tests the profiles agents are
run with, and reads the ACP agents a profile may run."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from app.access.deps import require_owner
from app.agents import acp_agents, actions, service
from app.agents.schemas import AcpAgentOut, AcpAgentsOut, AgentProfileIn, AgentProfileOut, AgentProfileTestOut
from app.audit import audited
from app.auth.deps import CurrentUser
from app.core.config import get_settings
from app.core.db import DbSession

router = APIRouter(prefix="/agent-profiles")


@router.get("", dependencies=[Depends(require_owner)])
async def list_profiles(db: DbSession) -> list[AgentProfileOut]:
    return await service.list_profiles(db)


@router.post("", status_code=201, dependencies=[Depends(require_owner), audited(actions.AGENT_PROFILE_CREATED)])
async def create_profile(body: AgentProfileIn, request: Request, db: DbSession, user: CurrentUser) -> AgentProfileOut:
    # `user` is the Owner who creates the profile.
    return await service.create_profile(db, request, user, body)


# Before the /{profile_id} routes.
@router.get("/agents", dependencies=[Depends(require_owner)])
async def list_acp_agents() -> AcpAgentsOut:
    return AcpAgentsOut(
        sandboxes=get_settings().sandboxes_on,
        agents=[
            AcpAgentOut(
                name=agent.name,
                label=agent.label,
                api_family=agent.api_family,
                api_base_example=agent.api_base_example,
                version=agent.version,
            )
            for agent in acp_agents.AGENTS
        ],
    )


@router.put("/{profile_id}", dependencies=[Depends(require_owner), audited(actions.AGENT_PROFILE_CHANGED)])
async def update_profile(
    profile_id: UUID, body: AgentProfileIn, request: Request, db: DbSession, user: CurrentUser
) -> AgentProfileOut:
    return await service.update_profile(db, request, user, profile_id, body)


@router.delete(
    "/{profile_id}", status_code=204, dependencies=[Depends(require_owner), audited(actions.AGENT_PROFILE_DELETED)]
)
async def delete_profile(profile_id: UUID, request: Request, db: DbSession, user: CurrentUser) -> Response:
    await service.delete_profile(db, request, user, profile_id)
    return Response(status_code=204)


@router.post("/{profile_id}/test", dependencies=[Depends(require_owner), audited(actions.AGENT_PROFILE_TESTED)])
async def test_profile(profile_id: UUID, request: Request, db: DbSession, user: CurrentUser) -> AgentProfileTestOut:
    return await service.test_profile(db, request, user, profile_id)
