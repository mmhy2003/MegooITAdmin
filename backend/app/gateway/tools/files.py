"""read_file and write_file: the agent proposes reading the start of one file, or writing exact edits to one (or a new
file's whole content). The approval holds the exact `head` command or the write's text; nothing is read from the server
before a person approved it."""

import shlex
from collections.abc import Callable
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import RiskClass
from app.core.config import get_settings
from app.executor import files
from app.executor.schemas import MAX_COMMAND
from app.gateway.classifier import DecisionModel
from app.gateway.dispatch import ToolSpec
from app.gateway.identity import Identity
from app.gateway.proposals import Plan, Ran
from app.gateway.tools.commands import DEFAULT_TIMEOUT_SECONDS, Text, TimeoutSeconds
from app.gateway.tools.common import resolve_servers, rules_step
from app.gateway.tools.servers import Args, ServerRef
from app.remote.files import PATH_MAX, clean_path

DEFAULT_MAX_KB = 64
MAX_KB = 1024
MAX_EDITS = 20

# Absolute and normalised; BadPath is a ValueError, so another path is refused invalid_arguments.
Path = Annotated[str, StringConstraints(min_length=1, max_length=PATH_MAX), AfterValidator(clean_path)]


class ReadFileArgs(Args):
    server: ServerRef
    path: Path
    as_root: bool = False
    max_kb: int = Field(default=DEFAULT_MAX_KB, ge=1, le=MAX_KB)
    reason: Text
    timeout_seconds: TimeoutSeconds = DEFAULT_TIMEOUT_SECONDS


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old: Annotated[str, StringConstraints(min_length=1)]
    new: str

    @model_validator(mode="after")
    def _changes_something(self) -> "Edit":
        if self.old == self.new:
            raise ValueError("an edit's new text is its old text")
        return self


class WriteFileArgs(Args):
    server: ServerRef
    path: Path
    edits: Annotated[list[Edit], Field(min_length=1, max_length=MAX_EDITS)] | None = None
    content: str | None = None
    as_root: bool = False
    reason: Text
    expected_effect: Text
    undo: Text
    timeout_seconds: TimeoutSeconds = DEFAULT_TIMEOUT_SECONDS

    @model_validator(mode="after")
    def _one_write_that_fits(self) -> "WriteFileArgs":
        if (self.edits is None) == (self.content is None):
            raise ValueError("exactly one of edits and content is given")
        if len(self.text) > MAX_COMMAND:
            raise ValueError("the write is too long for an approval")
        return self

    @property
    def text(self) -> str:
        """The approval's text: the canonical JSON of the write."""
        edits = None if self.edits is None else [(edit.old, edit.new) for edit in self.edits]
        return files.canonical(self.path, self.as_root, edits=edits, content=self.content)


def _shape(ran: Callable[[dict[str, Any]], dict[str, Any]]) -> Callable[[Ran], dict[str, Any]]:
    """The answer of a one-step, one-server plan: `ran` of its result, or the result's error."""

    def shape(done: Ran) -> dict[str, Any]:
        [result] = done.steps[0]["results"]
        if result.get("error"):
            return {"outcome": "run", "server": result["server"], "error": result["error"]}
        return {"outcome": "run", "server": result["server"], **ran(result)}

    return shape


def _read(path: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def read(result: dict[str, Any]) -> dict[str, Any]:
        if result["exit_status"] == 0 and not result["timed_out"]:
            return {"path": path, "content": result["output"], "truncated": result["truncated"]}
        return {"exit_status": result["exit_status"], "output": result["output"], "truncated": result["truncated"]}

    return read


def _written(path: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def written(result: dict[str, Any]) -> dict[str, Any]:
        return {"path": path, "diff": result["output"], "truncated": result["truncated"]}

    return written


async def plan_read_file(db: AsyncSession, identity: Identity, args: ReadFileArgs, model: DecisionModel | None) -> Plan:
    [server] = await resolve_servers(db, identity.access, [args.server])
    limit = args.max_kb * 1024
    # One byte past the limit, so a longer file is cut to the limit and answered truncated.
    command = f"{'sudo -n ' if args.as_root else ''}head -c {limit + 1} -- {shlex.quote(args.path)}"
    return Plan(
        group_id=server.server_group_id,
        servers=(server,),
        steps=(await rules_step(1, "command", command, path=args.path),),
        reason=args.reason,
        expected_effect=None,
        undo=None,
        timeout_seconds=args.timeout_seconds,
        output_limit_bytes=limit,
        shape=_shape(_read(args.path)),
    )


async def plan_write_file(
    db: AsyncSession, identity: Identity, args: WriteFileArgs, model: DecisionModel | None
) -> Plan:
    [server] = await resolve_servers(db, identity.access, [args.server])
    return Plan(
        group_id=server.server_group_id,
        servers=(server,),
        steps=(await rules_step(1, "file_write", args.text, path=args.path),),
        reason=args.reason,
        expected_effect=args.expected_effect,
        undo=args.undo,
        timeout_seconds=args.timeout_seconds,
        output_limit_bytes=get_settings().executor_max_output_bytes(),
        shape=_shape(_written(args.path)),
    )


READ_FILE = ToolSpec(
    name="read_file",
    description=(
        "Proposes reading the start of one file (`max_kb` KiB, 64 by default, at most 1024) on a Linux server, named "
        "by name or ID. The path is absolute. Say why (`reason`). The approval holds the exact `head` command; set "
        "`as_root` to read it through sudo, only where get_server says the command account has it. Nothing is read "
        "before a person approves, and this call waits for that decision, up to 15 minutes: set your tool timeout to "
        "20 minutes or more. The answer is `run` with the file's `content` and whether it was `truncated` (or the "
        "command's exit status and output when it failed), `rejected` with the person's reason, or `blocked`."
    ),
    arguments=ReadFileArgs,
    risk_class=RiskClass.SERVER_READ,
    plan=plan_read_file,
)

WRITE_FILE = ToolSpec(
    name="write_file",
    description=(
        "Proposes writing one file on a Linux server, named by name or ID: either exact `edits` (1 to 20, each an "
        "`old` text found exactly once in the file and the `new` text that replaces it, applied in order) or the "
        "whole `content` of a new file. The path is absolute. Say why (`reason`), what it will do "
        "(`expected_effect`) and how to undo it (`undo`). The approval holds exactly the path and your edits or "
        "content; nothing is read before a person approves, and this call waits for that decision, up to 15 minutes: "
        "set your tool timeout to 20 minutes or more. Set `as_root` to write through sudo, only where get_server says "
        "the command account has it. The answer is `run` with the change as a unified `diff` (or its `error`, such "
        "as edit_not_found or file_changed), `rejected` with the person's reason, or `blocked`."
    ),
    arguments=WriteFileArgs,
    risk_class=RiskClass.CHANGE,
    plan=plan_write_file,
)
