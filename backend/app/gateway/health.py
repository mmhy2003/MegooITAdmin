"""python -m app.gateway.health: the gateway's healthcheck. It asks the health route on the gateway's own address on the
core network, which answers 200 once the database is reachable."""

import sys
import urllib.request

from app.core.config import get_settings
from app.gateway.addresses import CORE_ALIAS, address_of


def main() -> int:
    settings = get_settings()
    try:
        url = f"http://{address_of(CORE_ALIAS)}:{settings.gateway_port}/health"
        with urllib.request.urlopen(url, timeout=2) as response:
            return 0 if response.status == 200 else 1
    except OSError:  # an unresolvable host, refused, timed out, or an HTTP error such as 503
        return 1


if __name__ == "__main__":
    sys.exit(main())
