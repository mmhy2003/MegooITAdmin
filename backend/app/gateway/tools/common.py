"""What the tools that propose work on servers share: the servers a call names, and the steps of its plan."""

from collections.abc import Callable, Sequence
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import RiskClass
from app.gateway.classifier import Classification, DecisionModel, classify
from app.gateway.classifier.paths import is_secret_path, mentions_secret_path
from app.gateway.dispatch import ToolRefused
from app.gateway.identity import Identity
from app.gateway.proposals import SECRET_PATH, Ran, Step
from app.gateway.tools.servers import resolve_server
from app.inventory.models import Server

NOT_A_LINUX_SERVER = "not_a_linux_server"
SERVERS_IN_SEVERAL_GROUPS = "servers_in_several_groups"
FILE_WRITE_RULE = "file_write"


async def resolve_servers(db: AsyncSession, identity: Identity, refs: Sequence[str]) -> tuple[Server, ...]:
    """The servers named by `refs`, each once, in run order: lower(name), then ID. A hidden or missing server is
    refused as resolve_server refuses it; then a server that is not Linux, then servers of more than one group."""
    servers: dict = {}
    for ref in refs:
        server = await resolve_server(db, identity, ref)
        servers.setdefault(server.id, server)
    for server in servers.values():
        if server.os != "linux":
            raise ToolRefused(NOT_A_LINUX_SERVER, server=server)
    if len({server.server_group_id for server in servers.values()}) > 1:
        raise ToolRefused(SERVERS_IN_SEVERAL_GROUPS)
    return tuple(sorted(servers.values(), key=lambda server: (server.name.lower(), server.id)))


def _flags(secret_path: bool) -> tuple[str, ...]:
    return (SECRET_PATH,) if secret_path else ()


async def classified_step(
    number: int, command: str, secret_names: Sequence[str], model: DecisionModel | None, editable: bool
) -> Step:
    """A command the agent wrote: classed with the decision model, when there is one, and by the rules alone for the
    allowlist; flagged when it names a known secret path."""
    classification = await classify(command, secret_names, model)
    rules_alone = await classify(command, (), None)
    return Step(
        number=number,
        kind="command",
        command=command,
        secret_names=tuple(secret_names),
        classification=classification,
        rules_class=rules_alone.risk_class,
        flags=_flags(mentions_secret_path(command)),
        editable=editable,
    )


async def rules_step(
    number: int, kind: Literal["command", "file_write"], command: str, path: str | None = None
) -> Step:
    """A step a tool built, classed by the rules alone and never editable: a command, or a file write, which is a
    change. Flagged when its path, or for a command any word of it, is a known secret path."""
    secret_path = path is not None and is_secret_path(path)
    if kind == "file_write":
        classification = Classification(RiskClass.CHANGE, FILE_WRITE_RULE, model_asked=False, probabilities=None)
    else:
        classification = await classify(command, (), None)
        secret_path = secret_path or mentions_secret_path(command)
    return Step(
        number=number,
        kind=kind,
        command=command,
        secret_names=(),
        classification=classification,
        rules_class=classification.risk_class,
        flags=_flags(secret_path),
        editable=False,
    )


def shape_one(ran: Callable[[dict[str, Any]], dict[str, Any]]) -> Callable[[Ran], dict[str, Any]]:
    """The answer of a one-step, one-server plan: `ran` of its result, or the result's error."""

    def shape(done: Ran) -> dict[str, Any]:
        [result] = done.steps[0]["results"]
        if result.get("error"):
            return {"outcome": "run", "server": result["server"], "error": result["error"]}
        return {"outcome": "run", "server": result["server"], **ran(result)}

    return shape
