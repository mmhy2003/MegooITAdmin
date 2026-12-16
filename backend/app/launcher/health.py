"""python -m app.launcher.health: the launcher's healthcheck. It asks the health route on the door's own address on
the launch network."""

import socket
import sys
import urllib.request

from app.core.config import get_launcher_settings

DOOR_ALIAS = "launcher-door"  # the launcher's alias on the launch network


def main() -> int:
    settings = get_launcher_settings()
    try:
        url = f"http://{socket.gethostbyname(DOOR_ALIAS)}:{settings.launcher_port}/health"
        with urllib.request.urlopen(url, timeout=2) as response:
            return 0 if response.status == 200 else 1
    except OSError:  # an unresolvable host, refused, timed out, or an HTTP error
        return 1


if __name__ == "__main__":
    sys.exit(main())
