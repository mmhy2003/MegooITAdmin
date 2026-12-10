"""read_logs: the agent proposes reading the last lines of one log source of a server: its journal (of one unit or
all), a file the group's log file allowlist names, or a Docker container's log. The person needs View logs in the
server's group. The approval holds the exact command, which the rules class as a server read."""

import shlex
from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Permission
from app.audit import RiskClass
from app.gateway.classifier import DecisionModel
from app.gateway.dispatch import ToolSpec
from app.gateway.identity import Identity
from app.gateway.proposals import Blocked, Plan
from app.gateway.tools.commands import DEFAULT_TIMEOUT_SECONDS, MAX_OUTPUT_LIMIT_KB, Text, TimeoutSeconds
from app.gateway.tools.common import resolve_servers, rules_step, shape_one
from app.gateway.tools.servers import Args, ServerRef
from app.logs import allowlist, sources
from app.ssh.client import CTL

DEFAULT_LINES = 200
MAX_LINES = 1000
NOT_ALLOWED = "not_allowed"


class _Source(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Journal(_Source):
    kind: Literal["journal"]
    unit: Annotated[str, StringConstraints(pattern=f"^{sources.UNIT.pattern}$")] | None = None


class File(_Source):
    kind: Literal["file"]
    path: Annotated[str, AfterValidator(sources.check_path)]


class Container(_Source):
    kind: Literal["container"]
    name: Annotated[str, StringConstraints(pattern=f"^{sources.CONTAINER.pattern}$")]


class ReadLogsArgs(Args):
    server: ServerRef
    source: Annotated[Journal | File | Container, Field(discriminator="kind")]
    lines: int = Field(default=DEFAULT_LINES, ge=1, le=MAX_LINES)
    reason: Text
    timeout_seconds: TimeoutSeconds = DEFAULT_TIMEOUT_SECONDS


def command_of(source: Journal | File | Container, lines: int) -> str:
    """The one command that prints the source's last `lines` lines. Each field is a plain word already."""
    match source:
        case Journal():
            unit = "" if source.unit is None else f" -u {source.unit}"
            return f"journalctl --no-pager -o short-iso -n {lines}{unit}"
        case File():
            return f"tail -n {lines} -- {shlex.quote(source.path)}"
        case Container():
            return f"sudo -n {CTL} docker logs {source.name} --tail {lines}"


def _lines(source: dict[str, Any]) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def lines(result: dict[str, Any]) -> dict[str, Any]:
        if result["exit_status"] == 0 and not result["timed_out"]:
            return {"source": source, "lines": result["output"].splitlines(), "truncated": result["truncated"]}
        return {"exit_status": result["exit_status"], "output": result["output"], "truncated": result["truncated"]}

    return lines


async def plan_read_logs(db: AsyncSession, identity: Identity, args: ReadLogsArgs, model: DecisionModel | None) -> Plan:
    [server] = await resolve_servers(db, identity.access, [args.server])
    group_id = server.server_group_id
    if not identity.access.allows(Permission.VIEW_LOGS, group_id):
        raise Blocked(NOT_ALLOWED, server=server)
    if isinstance(args.source, File):
        patterns = (await allowlist.patterns_of(db, [group_id])).get(group_id, [])
        if not allowlist.matches(args.source.path, patterns):
            raise Blocked(NOT_ALLOWED, server=server)
    command = command_of(args.source, args.lines)
    path = args.source.path if isinstance(args.source, File) else None
    return Plan(
        group_id=group_id,
        servers=(server,),
        steps=(await rules_step(1, "command", command, path=path),),
        reason=args.reason,
        expected_effect=None,
        undo=None,
        timeout_seconds=args.timeout_seconds,
        output_limit_bytes=MAX_OUTPUT_LIMIT_KB * 1024,
        shape=shape_one(_lines(args.source.model_dump(mode="json", exclude_none=True))),
    )


READ_LOGS = ToolSpec(
    name="read_logs",
    description=(
        "Proposes reading the last `lines` lines (200 by default, at most 1000) of one log source of a Linux server, "
        "named by name or ID: the journal (`{\"kind\": \"journal\"}`, with an optional `unit`), a file "
        "(`{\"kind\": \"file\", \"path\": ...}`, which must match the group's log file allowlist), or a Docker "
        "container (`{\"kind\": \"container\", \"name\": ...}`). Say why (`reason`). Your person needs View logs in "
        "the server's group. The approval holds the exact command; this call waits for the decision, up to 15 "
        "minutes: set your tool timeout to 20 minutes or more. The answer is `run` with the `lines` and whether they "
        "were `truncated` (or the command's exit status and output when it failed), `rejected` with the person's "
        "reason, or `blocked`."
    ),
    arguments=ReadLogsArgs,
    risk_class=RiskClass.SERVER_READ,
    plan=plan_read_logs,
)
