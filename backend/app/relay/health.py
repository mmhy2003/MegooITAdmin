"""python -m app.relay.health: the relay's healthcheck. It asks the health route on the relay's own address on the
sandbox network, which answers 200 once the database is reachable."""

import sys
import urllib.request

from app.core.config import get_settings
from app.relay.addresses import RELAY_ALIAS, address_of


def main() -> int:
    settings = get_settings()
    try:
        url = f"http://{address_of(RELAY_ALIAS)}:{settings.relay_port}/health"
        with urllib.request.urlopen(url, timeout=2) as response:
            return 0 if response.status == 200 else 1
    except OSError:  # an unresolvable host, refused, timed out, or an HTTP error such as 503
        return 1


if __name__ == "__main__":
    sys.exit(main())
