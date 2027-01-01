"""python -m app.indexer.start: the indexer container's entrypoint. With the master key it makes sure that both keys of
app.search.keys exist, waiting while Meilisearch does not answer. Then python -m app.indexer takes this process's place,
with the indexer's own key and without the master key."""

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

from app.core.config import get_settings
from app.search.client import Meili, MeiliForbidden, MeiliUnavailable
from app.search.keys import INDEXER, KEYS, value

logger = logging.getLogger("app.indexer")
TRY_AGAIN = 2.0  # seconds


async def ensure_keys(meili: Meili) -> None:
    """Both keys as app.search.keys describes them. A key's rights cannot be changed, so another one is replaced."""
    for key in KEYS.values():
        found = await meili.key(key.uid)
        if found is not None:
            same = (sorted(found["actions"]) == sorted(key.actions)
                    and sorted(found["indexes"]) == sorted(key.indexes))
            if same:
                continue
            await meili.delete_key(key.uid)
        await meili.create_key(key.body())


async def wait_for_keys(meili: Meili, heartbeat: Path, *, pause: float = TRY_AGAIN) -> None:
    """ensure_keys, again and again until Meilisearch answers. The heartbeat stays fresh meanwhile."""
    while True:
        heartbeat.touch()
        try:
            return await ensure_keys(meili)
        except MeiliUnavailable as error:
            logger.warning("Waiting for Meilisearch (%s)", error.code)
        await asyncio.sleep(pause)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for name in ("MEILI_URL", "MEILI_MASTER_KEY"):
        if not os.environ.get(name):
            print(f"{name} is not set", file=sys.stderr)
            sys.exit(1)
    url, master_key = os.environ["MEILI_URL"], os.environ["MEILI_MASTER_KEY"]

    async def run() -> bool:
        """True once the keys exist, False when SIGTERM came first."""
        # The container's first process ignores SIGTERM unless it says what to do. The loop only notes it, as an
        # exception raised by a signal handler could come up inside a library, which may change or lose it.
        stop = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
        meili = Meili(url, master_key)
        waiting = asyncio.create_task(wait_for_keys(meili, Path(get_settings().indexer_heartbeat_file)))
        stopped = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait([waiting, stopped], return_when=asyncio.FIRST_COMPLETED)
            if waiting.done():
                waiting.result()  # raises what ended it
        finally:
            for task in (waiting, stopped):
                task.cancel()
            await asyncio.gather(waiting, stopped, return_exceptions=True)
            await meili.close()
        return not stop.is_set()

    try:
        ready = asyncio.run(run())
    except MeiliForbidden:
        print("Meilisearch refused MEILI_MASTER_KEY: restart meilisearch, backend and indexer", file=sys.stderr)
        sys.exit(1)
    if not ready:
        sys.exit(0)

    environment = {name: held for name, held in os.environ.items() if name != "MEILI_MASTER_KEY"}
    environment["MEILI_KEY"] = value(master_key, INDEXER)
    # A new process image: popping the variable would leave it in /proc/1/environ.
    os.execvpe(sys.executable, [sys.executable, "-m", "app.indexer"], environment)


if __name__ == "__main__":
    main()
