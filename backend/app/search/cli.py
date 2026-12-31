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
TAKEN_WITHIN = 60.0  # seconds a request may wait for the indexer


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
    shown: dict[str, int] = {}
    deadline = monotonic() + TAKEN_WITHIN
    while True:
        async with SessionLocal() as session:
            state, progress, error = (await session.execute(query)).one()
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
        if state != "waiting":
            # An indexer that restarts puts the request back to waiting: it then has the whole time again.
            deadline = monotonic() + TAKEN_WITHIN
        elif monotonic() >= deadline:
            print("The indexer did not take the request. Is it running? See make logs.", file=sys.stderr)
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
