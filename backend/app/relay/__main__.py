"""python -m app.relay: the model relay's process. It checks its session key, then serves the relay only on its
address on the sandbox network, found from its alias there; never on the core, vault or egress networks it also joins.
A failed start exits with status 1, so that Compose restarts the relay."""

import asyncio
import logging
import sys

import uvicorn

from app.core.config import get_settings
from app.core.serve import serve_all
from app.relay import tokens
from app.relay.addresses import RELAY_ALIAS, address_of
from app.relay.main import create_app
from app.relay.upstream import UpstreamGuard

logger = logging.getLogger("app.relay")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = get_settings()
        tokens.check_key_setting(settings)
        guard = UpstreamGuard.from_proc()
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings, guard=guard),
                host=address_of(RELAY_ALIAS),
                port=settings.relay_port,
                proxy_headers=False,
                log_level="info",
            )
        )
        asyncio.run(serve_all([server], "The relay's listener stopped, so the relay stopped."))
    except (RuntimeError, OSError) as error:  # OSError: an alias that does not resolve, or no routing table
        print(error, file=sys.stderr)
        sys.exit(1)
    except Exception:
        logger.exception("The relay failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
