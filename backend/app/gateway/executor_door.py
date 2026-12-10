"""The gateway's client of the executor's door. An execution answers its result as the door sent it, or a refusal
with the reason the agent is told: executor_unavailable when the door does not answer, does not take the gateway's
token or fails, else the reason the door gave (and for not_approved, why). The log holds statuses and reasons, never
a command or an output."""

import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger("app.gateway")

EXECUTOR_UNAVAILABLE = "executor_unavailable"
BAD_REQUEST = "bad_request"
READY_TIMEOUT = 2.0
CONNECT_TIMEOUT = 5.0
# Past the execution's own time limit: the door answers once the command timed out.
READ_MARGIN_SECONDS = 30
REFUSALS = (404, 409, 422)


@dataclass(frozen=True)
class DoorRefusal:
    reason: str
    why: str | None = None


DoorAnswer = dict[str, Any] | DoorRefusal


class ExecutorDoor:
    def __init__(self, url: str, token: str | None, client: httpx.AsyncClient | None = None) -> None:
        self.url = url.rstrip("/")
        self._token = token
        self._client = client

    async def _send(self, method: str, path: str, timeout: httpx.Timeout, **kwargs: Any) -> httpx.Response:
        if self._client is not None:
            return await self._client.request(method, self.url + path, timeout=timeout, **kwargs)
        async with httpx.AsyncClient() as client:
            return await client.request(method, self.url + path, timeout=timeout, **kwargs)

    async def ready(self) -> bool:
        """True when the door's health route answers 200 within two seconds."""
        try:
            response = await self._send("GET", "/internal/health", httpx.Timeout(READY_TIMEOUT))
        except httpx.HTTPError as exc:
            logger.warning("executor door: not ready (%s)", type(exc).__name__)
            return False
        return response.status_code == 200

    async def execute(self, body: dict[str, Any], timeout_seconds: int) -> DoorAnswer:
        """One execution: its result, or why the door did not run it."""
        if not self._token:
            logger.error("EXECUTOR_TOKEN is not set: the executor's door cannot be asked")
            return DoorRefusal(EXECUTOR_UNAVAILABLE)
        timeout = httpx.Timeout(CONNECT_TIMEOUT, read=timeout_seconds + READ_MARGIN_SECONDS)
        try:
            response = await self._send(
                "POST",
                "/internal/executions",
                timeout,
                json=body,
                headers={"Authorization": f"Bearer {self._token}"},
            )
        except httpx.HTTPError as exc:
            logger.warning("executor door: no answer (%s)", type(exc).__name__)
            return DoorRefusal(EXECUTOR_UNAVAILABLE)
        try:
            answer = response.json()
        except ValueError:
            answer = None
        status = response.status_code
        if status == 200 and isinstance(answer, dict):
            return answer
        if status in REFUSALS:
            refusal = _refusal(answer.get("detail") if isinstance(answer, dict) else None)
            logger.info("executor door: %s %s%s", status, refusal.reason, f" ({refusal.why})" if refusal.why else "")
            return refusal
        if status == 401:
            logger.error("the executor's door refused the gateway's token")
        else:
            logger.warning("executor door: answered %s", status)
        return DoorRefusal(EXECUTOR_UNAVAILABLE)


def _refusal(detail: Any) -> DoorRefusal:
    """The door's detail: a reason, or {reason, why} for a refused basis. A list is FastAPI's own check of the body."""
    if isinstance(detail, str):
        return DoorRefusal(detail)
    if isinstance(detail, dict) and isinstance(detail.get("reason"), str):
        why = detail.get("why")
        return DoorRefusal(detail["reason"], why if isinstance(why, str) else None)
    return DoorRefusal(BAD_REQUEST)
