"""run_command: the agent proposes one command, or an ordered plan of up to ten, on servers of one group, with the
secrets they need by name and why. Each step is classed by the classifier and may be edited by a person before they
approve it; the call waits for the decision and answers what ran."""

from typing import Annotated, Any

from pydantic import AfterValidator, Field, StringConstraints, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import RiskClass
from app.core.config import get_settings
from app.executor.schemas import MAX_COMMAND, MAX_SECRETS, NAME
from app.gateway.classifier import DecisionModel
from app.gateway.dispatch import ToolSpec
from app.gateway.identity import Identity
from app.gateway.proposals import Plan, Ran
from app.gateway.tools.common import classified_step, resolve_servers
from app.gateway.tools.servers import Args, ServerRef

MAX_SERVERS = 20
MAX_STEPS = 10
DEFAULT_TIMEOUT_SECONDS = 60
DEFAULT_OUTPUT_LIMIT_KB = 32
MAX_OUTPUT_LIMIT_KB = 256

Command = Annotated[str, StringConstraints(min_length=1, max_length=MAX_COMMAND)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=2000)]


def _within_the_executors_limit(timeout: int) -> int:
    if timeout > get_settings().executor_max_timeout_seconds:
        raise ValueError("the timeout is past the executor's limit")
    return timeout


TimeoutSeconds = Annotated[int, Field(ge=1), AfterValidator(_within_the_executors_limit)]


class RunCommandArgs(Args):
    servers: Annotated[list[ServerRef], Field(min_length=1, max_length=MAX_SERVERS)]
    command: Command | None = None
    steps: Annotated[list[Command], Field(min_length=1, max_length=MAX_STEPS)] | None = None
    secrets: Annotated[
        list[Annotated[str, StringConstraints(pattern=NAME)]], Field(max_length=MAX_SECRETS)
    ] = []
    reason: Text
    expected_effect: Text
    undo: Text
    timeout_seconds: TimeoutSeconds = DEFAULT_TIMEOUT_SECONDS
    output_limit_kb: int = Field(default=DEFAULT_OUTPUT_LIMIT_KB, ge=1, le=MAX_OUTPUT_LIMIT_KB)

    @field_validator("servers")
    @classmethod
    def _distinct_servers(cls, servers: list[str]) -> list[str]:
        if len(set(servers)) != len(servers):
            raise ValueError("a server is named twice")
        return servers

    @field_validator("secrets")
    @classmethod
    def _distinct_secrets(cls, secrets: list[str]) -> list[str]:
        if len({name.lower() for name in secrets}) != len(secrets):
            raise ValueError("a secret is named twice, without regard to case")
        return secrets

    @model_validator(mode="after")
    def _one_command_or_steps(self) -> "RunCommandArgs":
        if (self.command is None) == (self.steps is None):
            raise ValueError("exactly one of command and steps is given")
        if any("\x00" in command for command in self.commands):
            raise ValueError("a command holds a NUL byte")
        return self

    @property
    def commands(self) -> list[str]:
        return [self.command] if self.command is not None else list(self.steps or [])


def shape_run(ran: Ran) -> dict[str, Any]:
    return {"outcome": "run", "steps": ran.steps, "failed_at": ran.failed_at}


async def plan_run_command(
    db: AsyncSession, identity: Identity, args: RunCommandArgs, model: DecisionModel | None
) -> Plan:
    servers = await resolve_servers(db, identity.access, args.servers)
    steps = tuple(
        [
            await classified_step(number, command, args.secrets, model, editable=True)
            for number, command in enumerate(args.commands, start=1)
        ]
    )
    return Plan(
        group_id=servers[0].server_group_id,
        servers=servers,
        steps=steps,
        reason=args.reason,
        expected_effect=args.expected_effect,
        undo=args.undo,
        timeout_seconds=args.timeout_seconds,
        output_limit_bytes=args.output_limit_kb * 1024,
        shape=shape_run,
    )


RUN_COMMAND = ToolSpec(
    name="run_command",
    description=(
        "Proposes a shell command, or an ordered plan of up to 10 commands (`steps`), on up to 20 Linux servers of "
        "one server group, named by name or ID. Name the secrets the commands use in `secrets` and write their "
        "environment variables (see list_secrets); their values are injected and redacted from the output. Say why "
        "(`reason`), what it will do (`expected_effect`) and how to undo it (`undo`). A person approves, edits or "
        "rejects the proposal, and this call waits for that decision, up to 15 minutes: set your tool timeout to 20 "
        "minutes or more. Approved steps run in order, one server after the other, and stop at the first failure. "
        "Commands run as the server's command account: write `sudo` only where get_server says that account has it. "
        "The answer is `run` with each step's results, `rejected` with the person's reason, or `blocked`."
    ),
    arguments=RunCommandArgs,
    risk_class=RiskClass.CHANGE,
    plan=plan_run_command,
)
