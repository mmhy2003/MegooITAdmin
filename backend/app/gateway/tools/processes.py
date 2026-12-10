"""list_processes: the agent proposes listing a server's processes. The person needs View processes in the server's
group. Every call asks the server the same one `ps` command, whatever its sort and limit, so one allowlist entry
covers them all; the gateway parses the rows, sorts them, cuts them and labels each with its unit or container."""

from collections.abc import Callable
from typing import Any, Literal

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.access.permissions import Permission
from app.audit import RiskClass
from app.gateway.classifier import DecisionModel
from app.gateway.dispatch import ToolSpec
from app.gateway.identity import Identity
from app.gateway.proposals import Blocked, Plan
from app.gateway.tools.commands import DEFAULT_TIMEOUT_SECONDS, MAX_OUTPUT_LIMIT_KB, Text, TimeoutSeconds
from app.gateway.tools.common import resolve_servers, rules_step, shape_one
from app.gateway.tools.logs import NOT_ALLOWED
from app.gateway.tools.servers import Args, ServerRef
from app.processes.labels import label_of

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
PS_COMMAND = "ps -ww -eo pid=,ppid=,user:32=,pcpu=,pmem=,etimes=,cgroup:4096=,args="
FIELDS = 8  # pid, ppid, user, pcpu, pmem, etimes, cgroup, args

Sort = Literal["cpu", "memory"]


class ListProcessesArgs(Args):
    server: ServerRef
    sort: Sort = "cpu"
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    reason: Text
    timeout_seconds: TimeoutSeconds = DEFAULT_TIMEOUT_SECONDS


def _row(line: str) -> dict[str, Any] | None:
    parts = line.split(None, FIELDS - 1)
    if len(parts) < FIELDS:
        return None
    pid, _, user, cpu, memory, _, cgroup, command = parts
    try:
        row = {"pid": int(pid), "user": user, "cpu": float(cpu), "memory": float(memory), "command": command}
    except ValueError:
        return None
    label = label_of(cgroup, {})
    kind = None if label is None else label["kind"]
    return {
        **row,
        "unit": label["name"] if kind == "unit" else None,
        "container": label["name"] if kind == "container" else None,
    }


def processes_of(output: str, sort: Sort, limit: int) -> tuple[list[dict[str, Any]], bool]:
    """The rows of PS_COMMAND's output, highest `sort` first, cut to `limit`; and whether rows were cut. A line that
    does not parse is left out."""
    rows = [row for row in map(_row, output.splitlines()) if row is not None]
    rows.sort(key=lambda row: row[sort], reverse=True)
    return rows[:limit], len(rows) > limit


def _processes(sort: Sort, limit: int) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def processes(result: dict[str, Any]) -> dict[str, Any]:
        if result["exit_status"] == 0 and not result["timed_out"]:
            rows, cut = processes_of(result["output"], sort, limit)
            return {"processes": rows, "truncated": cut or result["truncated"]}
        return {"exit_status": result["exit_status"], "output": result["output"], "truncated": result["truncated"]}

    return processes


async def plan_list_processes(
    db: AsyncSession, identity: Identity, args: ListProcessesArgs, model: DecisionModel | None
) -> Plan:
    [server] = await resolve_servers(db, identity.access, [args.server])
    if not identity.access.allows(Permission.VIEW_PROCESSES, server.server_group_id):
        raise Blocked(NOT_ALLOWED, server=server)
    return Plan(
        group_id=server.server_group_id,
        servers=(server,),
        steps=(await rules_step(1, "command", PS_COMMAND),),
        reason=args.reason,
        expected_effect=None,
        undo=None,
        timeout_seconds=args.timeout_seconds,
        # The tools' largest limit, so the sort sees every row of all but the largest tables (a cut one is answered
        # truncated); the answer holds at most `limit` of them.
        output_limit_bytes=MAX_OUTPUT_LIMIT_KB * 1024,
        shape=shape_one(_processes(args.sort, args.limit)),
    )


LIST_PROCESSES = ToolSpec(
    name="list_processes",
    description=(
        "Proposes listing the processes of a Linux server, named by name or ID: the `limit` (50 by default, at most "
        "200) with the highest `sort` (`cpu`, the default, or `memory`), each with its PID, user, CPU and memory "
        "percent (CPU is the average since the process started), command line, and its systemd unit or container. "
        "Say why (`reason`). Your person needs View processes in the server's group. The approval holds one fixed "
        "`ps` command; this call waits for the decision, up to 15 minutes: set your tool timeout to 20 minutes or "
        "more. The answer is `run` with the `processes` and whether rows were `truncated` (or the command's exit "
        "status and output when it failed), `rejected` with the person's reason, or `blocked`."
    ),
    arguments=ListProcessesArgs,
    risk_class=RiskClass.SERVER_READ,
    plan=plan_list_processes,
)
