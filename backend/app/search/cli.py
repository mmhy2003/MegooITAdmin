"""Host command, run in the backend container: python -m app.search.cli reindex. It asks the indexer for a rebuild of
every index and shows how that goes."""

import argparse
import asyncio
import sys
from asyncio import sleep
from time import monotonic

from sqlalchemy import select

from app.core.db import SessionLocal, engine
from app.search.indexes import INDEXES
from app.search.models import SearchRebuild

EVERY = 1.0  # seconds between two looks at the request
TAKEN_WITHIN = 60.0  # seconds a request may wait for the indexer, or for an earlier rebuild to move on


async def reindex() -> int:
    """Adds the request and follows it to its end. The indexer works it off, whether or not this command still runs."""
    async with SessionLocal() as session:
        request = SearchRebuild(asked_by="cli", reason="command", indexes=list(INDEXES))
        session.add(request)
        await session.commit()
    # Flushed line by line: make reindex runs without a terminal.
    print("Waiting for the indexer...", flush=True)

    query = select(SearchRebuild.state, SearchRebuild.progress, SearchRebuild.error).where(
        SearchRebuild.id == request.id
    )
    # The indexer does one rebuild at a time.
    running = select(SearchRebuild.id, SearchRebuild.progress).where(
        SearchRebuild.state == "running", SearchRebuild.id != request.id
    )
    earlier = None
    told = False
    shown: dict[str, int] = {}
    deadline = monotonic() + TAKEN_WITHIN
    while True:
        async with SessionLocal() as session:
            state, progress, error = (await session.execute(query)).one()
            before, earlier = earlier, (await session.execute(running)).first()
        for name in INDEXES:
            if name in progress and progress[name][0] != shown.get(name):
                written, total = progress[name]
                print(f"{name}: {written} of {total}", flush=True)
                shown[name] = written
        if state == "done":
            print(f"Rebuilt {len(INDEXES)} indexes.")
            return 0
        if state == "failed":
            print(f"The rebuild failed: {error}", file=sys.stderr)
            return 1
        if state == "waiting" and earlier is not None and not told:
            print("An earlier rebuild is still going on. This one begins after it.", flush=True)
            told = True
        if state != "waiting" or earlier != before:
            # An indexer that restarts puts the request back to waiting: it then has the whole time again. So it has
            # each time an earlier rebuild moves on. One that stands still may be left from an indexer that stopped.
            deadline = monotonic() + TAKEN_WITHIN
        elif monotonic() >= deadline:
            if earlier is None:
                print("The indexer did not take the request. Is it running? See make logs.", file=sys.stderr)
            else:
                print(f"An earlier rebuild has not moved on for {TAKEN_WITHIN:.0f} seconds. Is the indexer running?"
                      " See make logs.", file=sys.stderr)
            print("The request stays: the indexer rebuilds once it runs.", file=sys.stderr)
            return 1
        await sleep(EVERY)


async def _run() -> int:
    try:
        return await reindex()
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.search.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("reindex", help="Rebuild every search index beside the live one and swap it in")
    parser.parse_args(argv)
    return asyncio.run(_run())


if __name__ == "__main__":
    sys.exit(main())
