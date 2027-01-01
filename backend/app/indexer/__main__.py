"""python -m app.indexer: the indexer's process, which app.indexer.start runs once the keys exist. It waits for the
database, then for the lock that lets one indexer work, and turns: the changes in the outbox, a piece of a rebuild, and
the nightly check when there is nothing else. SIGTERM ends it in the middle of a turn, which loses nothing: a row is
done only after its document is written. If anything else ends it, the process exits with status 1, so that Compose
restarts it."""

import asyncio
import logging
import signal
import sys
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

from app.audit import AuditChainBusy
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.indexer.nightly import Nightly
from app.indexer.outbox import Outbox
from app.indexer.rebuild import Rebuilder
from app.kb.loops import INDEXER, one_at_a_time
from app.search.client import Meili, MeiliError, MeiliForbidden
from app.vault.crypto import VaultError

logger = logging.getLogger("app.indexer")
# Seconds.
CHECK_EVERY = 300.0  # between two looks at whether the live indexes are the ones the indexer built
STUCK_AFTER = 300.0  # without the end of a turn: the heartbeat stops
BEAT_EVERY = 10.0
LOCK_EVERY = 5.0  # between two tries to take the lock, and two looks at whether it is still held


@dataclass
class Pulse:
    """When the last turn ended."""

    turned: float = field(default_factory=time.monotonic)


async def work(
    stop: asyncio.Event, sessions: async_sessionmaker[AsyncSession], meili: Meili, pulse: Pulse, *, pause: float = 1.0
) -> None:
    """Turns until `stop` is set, with a pause after a turn that found nothing to do. A turn that fails is tried again.
    Raises MeiliForbidden: only a new start can make the key work."""
    outbox, rebuilder = Outbox(sessions, meili), Rebuilder(sessions, meili)
    nightly = Nightly(sessions, meili, rebuilder)
    resumed, checked = False, float("-inf")
    while not stop.is_set():
        busy = False
        try:
            if not resumed:
                await rebuilder.resume()
                resumed = True
            if time.monotonic() - checked >= CHECK_EVERY:
                await rebuilder.check()
                checked = time.monotonic()
            busy = await outbox.drain(rebuilder.beside) > 0
            busy = await rebuilder.step() or busy
            if not busy:
                await nightly.step(datetime.now(UTC))
        except MeiliForbidden:
            raise
        except (MeiliError, VaultError, SQLAlchemyError, AuditChainBusy, OSError) as error:
            logger.warning("The indexer's turn failed (%s), trying again", type(error).__name__)
        pulse.turned = time.monotonic()
        if not busy:
            await _pause(stop, pause)


async def beat(path: Path, pulse: Pulse) -> None:
    """Touches the heartbeat while the last turn is under STUCK_AFTER old."""
    while True:
        if time.monotonic() - pulse.turned < STUCK_AFTER:
            path.touch()
        await asyncio.sleep(BEAT_EVERY)


async def serve(
    stop: asyncio.Event, settings: Settings, sessions: async_sessionmaker[AsyncSession] = SessionLocal
) -> None:
    """Runs the indexer until `stop` is set. Raises when it ends before."""
    while not stop.is_set():  # wait for the database, without giving up
        try:
            async with sessions() as db:
                await db.execute(text("SELECT 1"))
            break
        except (SQLAlchemyError, OSError) as error:
            logger.warning("Waiting for the database (%s)", type(error).__name__)
            await _pause(stop, 5)
    if stop.is_set():
        return
    pulse = Pulse()
    meili = Meili(settings.meili_url, settings.meili_key)
    beating = asyncio.create_task(beat(Path(settings.indexer_heartbeat_file), pulse))
    indexing = asyncio.create_task(_index(stop, sessions, meili, pulse))
    try:
        await asyncio.wait([beating, indexing], return_when=asyncio.FIRST_COMPLETED)
        for task in (beating, indexing):
            if task.done():
                task.result()  # raises what ended it
    finally:
        for task in (beating, indexing):
            task.cancel()
        await asyncio.gather(beating, indexing, return_exceptions=True)
        await meili.close()


async def _index(
    stop: asyncio.Event, sessions: async_sessionmaker[AsyncSession], meili: Meili, pulse: Pulse
) -> None:
    """Takes the lock, waiting while another indexer holds it, and works. Returns once `stop` is set."""
    waited = False
    while not stop.is_set():
        async with one_at_a_time(sessions, INDEXER) as lock:
            if lock is not None:
                await _work_while_held(lock, stop, sessions, meili, pulse)
                return
        if not waited:
            logger.info("Another indexer works. This one waits.")
            waited = True
        pulse.turned = time.monotonic()
        await _pause(stop, LOCK_EVERY)


async def _work_while_held(
    lock: AsyncConnection, stop: asyncio.Event, sessions: async_sessionmaker[AsyncSession], meili: Meili, pulse: Pulse
) -> None:
    """work(), which ends when `stop` is set. Raises when the lock's connection is lost, and the lock with it, as
    another indexer may work from then on."""
    working = asyncio.create_task(work(stop, sessions, meili, pulse))
    stopped = asyncio.create_task(stop.wait())
    try:
        while not (working.done() or stopped.done()):
            await lock.execute(text("SELECT 1"))
            await asyncio.wait([working, stopped], timeout=LOCK_EVERY, return_when=asyncio.FIRST_COMPLETED)
        if working.done():
            working.result()  # raises what ended it
    finally:
        for task in (working, stopped):
            task.cancel()
        await asyncio.gather(working, stopped, return_exceptions=True)


async def _pause(stop: asyncio.Event, seconds: float) -> None:
    """Waits, but not longer than until `stop` is set."""
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs each request otherwise
    settings = get_settings()
    for name, held in (("MEILI_URL", settings.meili_url), ("MEILI_KEY", settings.meili_key)):
        if not held:
            print(f"{name} is not set: python -m app.indexer.start starts the indexer", file=sys.stderr)
            sys.exit(1)

    async def run() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        logger.info("The indexer started.")
        await serve(stop, settings)
        logger.info("The indexer stopped.")

    try:
        asyncio.run(run())
    except Exception:
        logger.exception("The indexer failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
