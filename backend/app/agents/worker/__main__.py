"""python -m app.agents.worker: the agent worker's process. It checks the gateway's session key, waits for the database,
then runs the pop loop (when Valkey is set up), the scan, the idle sweep, the write-ups and the heartbeat. SIGTERM
cancels every running write-up, which fails as interrupted, and every running turn, which writes nothing: the next
start's scan finds them interrupted. If a loop ends by itself, or the key is missing, the process exits with status 1,
so that Compose restarts it."""

import asyncio
import logging
import signal
import sys
from contextlib import suppress
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.live import Live
from app.agents.worker import tasks
from app.agents.worker.runner import Runner
from app.agents.worker.write_ups import WriteUps
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.core.valkey import valkey_client
from app.gateway import tokens

logger = logging.getLogger("app.agents.worker")


async def serve(
    stop: asyncio.Event, settings: Settings, sessions: async_sessionmaker[AsyncSession] = SessionLocal
) -> None:
    """Runs the loops until `stop` is set, then cancels every write-up and turn. Raises when a loop ends before
    (RuntimeError when it returned)."""
    while not stop.is_set():  # wait for the database, without giving up
        try:
            async with sessions() as db:
                await db.execute(text("SELECT 1"))
            break
        except (SQLAlchemyError, OSError) as error:
            logger.warning("Waiting for the database (%s)", type(error).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), 5)
    if stop.is_set():
        return
    try:
        valkey = valkey_client(settings)
    except RuntimeError as error:
        logger.warning("%s Turns are found by the scan only.", error)
        valkey = None
    live = None if valkey is None else Live(valkey)
    runner = Runner(sessions, settings, live=live)
    write_ups = WriteUps(sessions, settings, live=live)
    runner.before_turn = write_ups.stop
    loops = [
        tasks.scan_loop(runner, sessions),
        tasks.sweep_loop(runner, sessions, settings.agent_session_idle_hours),
        write_ups.run(),
        tasks.heartbeat_loop(Path(settings.agent_heartbeat_file)),
    ]
    if valkey is not None:
        loops.append(tasks.pop_loop(runner, valkey))
    running = [asyncio.create_task(loop) for loop in loops]
    stopped = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait([stopped, *running], return_when=asyncio.FIRST_COMPLETED)
        for task in running:
            if task.done():
                raise task.exception() or RuntimeError(f"{task.get_coro().__qualname__} returned")
    finally:
        stopped.cancel()
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        await write_ups.close()
        await runner.close()
        if valkey is not None:
            await valkey.aclose()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    try:
        tokens.check_key_setting(settings)
    except RuntimeError as error:
        print(error, file=sys.stderr)
        sys.exit(1)

    async def run() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        logger.info("The agent worker started.")
        await serve(stop, settings)
        logger.info("The agent worker stopped.")

    try:
        asyncio.run(run())
    except Exception:
        logger.exception("The agent worker failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
