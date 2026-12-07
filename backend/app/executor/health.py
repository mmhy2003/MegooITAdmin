"""python -m app.executor.health: the executor's healthcheck. It asks the health route of both doors, the execution door
on the executor's own address on the exec network and the vault door on its address on the vault network; each answers
200 once the database is reachable. Healthy only while both do."""

import sys
import urllib.request

from app.core.config import get_settings
from app.executor.main import exec_address, vault_address


def _answers(address: str, port: int) -> bool:
    with urllib.request.urlopen(f"http://{address}:{port}/internal/health", timeout=2) as response:
        return response.status == 200


def main() -> int:
    settings = get_settings()
    try:
        execution = _answers(exec_address(settings.database_url), settings.executor_port)
        vault = _answers(vault_address(settings.vault_door_host), settings.vault_door_port)
    except OSError:  # an unresolvable host, refused, timed out, or an HTTP error such as 503
        return 1
    return 0 if execution and vault else 1


if __name__ == "__main__":
    sys.exit(main())
