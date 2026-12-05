"""python -m app.logs.worker: the logs worker's process, with the logs hub and the process hub on one set of server
connections. SIGTERM closes every source's and feed's channel and exits. If a hub ends by itself, a Valkey error for
one, the process exits with status 1, so that Compose restarts it."""

import asyncio
import logging
import signal
import sys
from pathlib import Path

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.valkey import valkey_client
from app.logs.worker.hub import Hub
from app.logs.worker.links import Links
from app.logs.worker.source import Limits
from app.processes.worker.hub import ProcessHub

logger = logging.getLogger("app.logs.worker")


async def serve(stop: asyncio.Event) -> None:
    """Runs both hubs until `stop` is set, then stops every source and feed. Raises the error that ended a hub when one
    ends before (RuntimeError when it returned). Without VALKEY_URL it raises RuntimeError: the worker needs Valkey."""
    settings = get_settings()
    valkey = valkey_client(settings)
    links = Links()
    hub = Hub(
        SessionLocal, valkey, limits=Limits(max_lines_per_second=settings.log_stream_max_lines_per_second), links=links
    )
    processes = ProcessHub(SessionLocal, valkey, links=links, run_id=hub.run_id)
    tasks = [
        asyncio.create_task(hub.run(Path(settings.logs_heartbeat_file))),
        asyncio.create_task(processes.run()),
    ]
    stopped = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait([stopped, *tasks], return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            if task.done():
                error = task.exception() or RuntimeError(f"{task.get_coro().__qualname__} returned")
                while isinstance(error, BaseExceptionGroup):  # the hub's task group: raise the error that ended it
                    error = error.exceptions[0]
                raise error
    finally:
        stopped.cancel()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(hub.stop(), processes.stop())
        await valkey.aclose()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    async def run() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        logger.info("The logs worker started.")
        await serve(stop)
        logger.info("The logs worker stopped.")

    try:
        asyncio.run(run())
    except Exception:
        logger.exception("The logs worker failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
