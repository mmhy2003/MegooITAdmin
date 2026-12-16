"""python -m app.launcher: the sandbox launcher's process, the only one that holds the Docker socket. It checks its
token, Docker and its sandbox network, removes the sandboxes an earlier start left, then serves its door on its address
on the launch network only. When it stops it removes every sandbox of its project again.

The launcher never takes an image, a command, a mount or an option from the worker: the worker names an agent on the
launcher's list, and the sandbox's shape is fixed in its code. It never pulls an image. A failed start exits with
status 1, so that Compose restarts the launcher."""

import asyncio
import logging
import socket
import sys

import uvicorn

from app.core.config import LauncherSettings, get_launcher_settings
from app.core.serve import serve_all
from app.launcher.door import create_app
from app.launcher.health import DOOR_ALIAS
from app.launcher.runtime import DockerRuntime, DockerUnavailable, RuntimeFailed
from app.launcher.startup import prepare

logger = logging.getLogger("app.launcher")


async def _run(settings: LauncherSettings) -> None:
    # Made inside the loop: aiodocker's client opens an aiohttp connector, which needs a running one.
    runtime = DockerRuntime(settings.launcher_docker_url)
    project: str | None = None
    try:
        project, network = await prepare(settings, runtime)
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings, runtime, project, network),
                host=socket.gethostbyname(DOOR_ALIAS),
                port=settings.launcher_port,
                proxy_headers=False,
                log_level="info",
                lifespan="on",
                timeout_graceful_shutdown=20,
            )
        )
        await serve_all([server], "The launcher's door stopped, so the launcher stopped.")
    finally:
        try:
            if project is not None:
                swept = await runtime.sweep(project)
                logger.info("Sandboxes removed on the way out: %d.", swept)
        except (DockerUnavailable, RuntimeFailed):
            # The next start's sweep removes them.
            logger.warning("the sandboxes could not be removed on the way out", exc_info=True)
        finally:
            await runtime.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = get_launcher_settings()
        asyncio.run(_run(settings))
    except (RuntimeError, OSError) as error:  # OSError: the door's alias does not resolve
        print(error, file=sys.stderr)
        sys.exit(1)
    except Exception:
        logger.exception("The launcher failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
