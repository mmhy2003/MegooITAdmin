"""Serving several uvicorn servers in one process, which stands or falls as one."""

import asyncio

import uvicorn


async def serve_all(servers: list[uvicorn.Server], message: str) -> None:
    """Runs the servers until one of them ends, then stops the others and fails the start with `message`. On a stop
    signal uvicorn re-raises the signal once its server is down, so the process ends by the signal before this raises."""
    tasks = {asyncio.create_task(server.serve()) for server in servers}
    _, running = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for server in servers:
        server.should_exit = True
    await asyncio.gather(*running, return_exceptions=True)
    raise RuntimeError(message)
