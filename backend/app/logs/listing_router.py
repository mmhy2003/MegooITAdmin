"""The routes /api/servers/{server_id}/log-units and /log-files: who holds View logs in a server's group reads its
systemd services, or its files that match the group's patterns, to pick a source. The logs worker lists them on the
server: the route asks on REQUESTS and waits for the answer on the request's own channel, then checks each entry
again. A failed listing answers 200 with its reason; only access answers with an error status. A read records no
event."""

import asyncio
import uuid
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import ValidationError
from valkey.exceptions import ValkeyError

from app.access.deps import require_grant
from app.access.permissions import Permission
from app.core.db import DbSession
from app.core.valkey import valkey_client
from app.inventory.deps import group_of_server
from app.inventory.models import Server
from app.logs.allowlist import matches, patterns_of
from app.logs.listing import MAX_FILES, MAX_UNITS
from app.logs.protocol import LISTING, REQUESTS, Listed, ListRequest, encode, listing_channel
from app.logs.schemas import LISTING_STATUSES, FilesOut, UnitsOut
from app.logs.sources import UNIT, check_path

CONFIRM_TIMEOUT = 5.0  # seconds Valkey has to confirm the subscription
ANSWER_TIMEOUT = 25.0  # seconds the worker has to answer, above its own 20 s listing timeout

router = APIRouter()
viewer = Depends(require_grant(Permission.VIEW_LOGS, group=group_of_server))


@router.get("/servers/{server_id}/log-units", dependencies=[viewer])
async def list_units(server_id: UUID, db: DbSession) -> UnitsOut:
    await _linux(db, server_id)
    answer = await ask_worker(server_id, "units")
    if isinstance(answer, str):
        return UnitsOut(status=answer, units=[], truncated=False)
    units = [unit for unit in answer.units if unit.unit.endswith(".service") and UNIT.fullmatch(unit.unit)]
    return UnitsOut(status="ok", units=units[:MAX_UNITS], truncated=answer.truncated)


@router.get("/servers/{server_id}/log-files", dependencies=[viewer])
async def list_files(server_id: UUID, db: DbSession) -> FilesOut:
    server = await _linux(db, server_id)
    patterns = (await patterns_of(db, [server.server_group_id])).get(server.server_group_id, [])
    answer = await ask_worker(server_id, "files")
    if isinstance(answer, str):
        return FilesOut(status=answer, files=[], truncated=False)
    files = [path for path in answer.files if _allowed(path, patterns)]
    return FilesOut(status="ok", files=files[:MAX_FILES], truncated=answer.truncated)


async def _linux(db: DbSession, server_id: UUID) -> Server:
    """The server (the guard saw it); 409 not_an_ssh_server unless Linux."""
    server = await db.get(Server, server_id)
    if server.os != "linux":
        raise HTTPException(409, "not_an_ssh_server")
    return server


def _allowed(path: str, patterns: list[str]) -> bool:
    """check_path passes and the path matches one of the patterns the route read itself."""
    try:
        check_path(path)
    except ValueError:
        return False
    return matches(path, patterns)


async def ask_worker(server_id: UUID, what: str) -> Listed | str:
    """The worker's listing, or why there is none: worker_unavailable when Valkey fails, nobody receives the request,
    or no answer comes within ANSWER_TIMEOUT; a reason outside LISTING_STATUSES, not_found and not_an_ssh_server
    included, is "failed"."""
    try:
        client = valkey_client()
    except RuntimeError:
        return "worker_unavailable"
    request_id = uuid.uuid4().hex
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(listing_channel(request_id))
        async with asyncio.timeout(CONFIRM_TIMEOUT):
            while (message := await pubsub.get_message(timeout=1.0)) is None or message["type"] != "subscribe":
                pass
        request = ListRequest(type="list", request_id=request_id, server_id=server_id, what=what)
        if await client.publish(REQUESTS, encode(request)) == 0:
            return "worker_unavailable"
        async with asyncio.timeout(ANSWER_TIMEOUT):
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message is None:
                    continue
                try:
                    answer = LISTING.validate_json(message["data"])
                except ValidationError:
                    continue
                if answer.request_id != request_id:
                    continue
                if isinstance(answer, Listed):
                    return answer if answer.what == what else "failed"
                return answer.reason if answer.reason in LISTING_STATUSES and answer.reason != "ok" else "failed"
    except (ValkeyError, OSError, TimeoutError):
        return "worker_unavailable"
    finally:
        await pubsub.aclose()
        await client.aclose()
