"""python -m app.gateway: the gateway's process. It checks its session key, then serves the gateway on its address on
the core network and on its address on the sandbox network, each found from its alias there; never on the exec
network. Before either listener starts, it ends the tool calls a stop left pending, once: a listener that is already
serving could otherwise take a call that the other's start then ends. When either listener stops, the other is stopped
too. While they serve, one loop keeps the knowledge base's passages ready. It runs here and not in the app, because
each listener has an app of its own. A failed start exits with status 1, so that Compose restarts the gateway."""

import asyncio
import logging
import sys
from contextlib import suppress

import uvicorn

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.serve import serve_all
from app.gateway import tokens
from app.gateway.addresses import CORE_ALIAS, SANDBOX_ALIAS, address_of
from app.gateway.main import create_app
from app.gateway.passage_loop import PassageLoop
from app.gateway.startup import end_interrupted

logger = logging.getLogger("app.gateway")


async def serve(servers: list[uvicorn.Server], sessions: async_sessionmaker[AsyncSession] = SessionLocal) -> None:
    await end_interrupted(sessions)
    passages = asyncio.create_task(PassageLoop(sessions).run())
    try:
        await serve_all(servers, "A listener of the gateway stopped, so the gateway stopped.")
    finally:
        passages.cancel()
        with suppress(asyncio.CancelledError):
            await passages


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = get_settings()
        tokens.check_key_setting(settings)
        # One listener when both aliases resolve alike, as on a single network.
        addresses = sorted({address_of(CORE_ALIAS), address_of(SANDBOX_ALIAS)})
        # One app per listener: an app's MCP session manager runs only once.
        servers = [
            uvicorn.Server(
                uvicorn.Config(
                    create_app(settings),
                    host=address,
                    port=settings.gateway_port,
                    proxy_headers=False,
                    log_level="info",
                    lifespan="on",
                )
            )
            for address in addresses
        ]
        asyncio.run(serve(servers))
    except (RuntimeError, OSError) as error:  # OSError: an alias that does not resolve
        print(error, file=sys.stderr)
        sys.exit(1)
    except Exception:
        logger.exception("The gateway failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
