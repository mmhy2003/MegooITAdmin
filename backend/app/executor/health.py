"""python -m app.executor.health: the executor's healthcheck. It asks the health route on the executor's own address on
the exec network, the only one it listens on; the route answers 200 once the database is reachable."""

import sys
import urllib.request

from app.core.config import get_settings
from app.executor.main import exec_address


def main() -> int:
    settings = get_settings()
    try:
        url = f"http://{exec_address(settings.database_url)}:{settings.executor_port}/internal/health"
        with urllib.request.urlopen(url, timeout=2) as response:
            return 0 if response.status == 200 else 1
    except OSError:  # an unresolvable database host, refused, timed out, or an HTTP error such as 503
        return 1


if __name__ == "__main__":
    sys.exit(main())
