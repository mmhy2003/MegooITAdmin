"""python -m app.gateway: the gateway's process. It checks its session key, then serves the gateway on its address on
the core network and on its address on the sandbox network, each found from its alias there; never on the exec
network. When either listener stops, the other is stopped too. A failed start exits with status 1, so that Compose
restarts the gateway."""

import asyncio
import logging
import sys

import uvicorn

from app.core.config import get_settings
from app.core.serve import serve_all
from app.gateway import tokens
from app.gateway.addresses import CORE_ALIAS, SANDBOX_ALIAS, address_of
from app.gateway.main import create_app

logger = logging.getLogger("app.gateway")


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
        asyncio.run(serve_all(servers, "A listener of the gateway stopped, so the gateway stopped."))
    except (RuntimeError, OSError) as error:  # OSError: an alias that does not resolve
        print(error, file=sys.stderr)
        sys.exit(1)
    except Exception:
        logger.exception("The gateway failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
