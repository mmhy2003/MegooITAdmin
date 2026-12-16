"""The launcher's start checks. Before its door opens, the launcher checks its token, reaches Docker, and finds its
project's sandbox network internal and without an address on the Docker host. Only then does it remove the sandboxes
a previous start left behind. Each failed check raises a RuntimeError that says what to do."""

import logging

from app.core.config import LauncherSettings
from app.launcher.door import check_token_setting
from app.launcher.runtime import DockerUnavailable, Runtime

logger = logging.getLogger("app.launcher")


async def prepare(settings: LauncherSettings, runtime: Runtime) -> tuple[str, str]:
    """The Compose project and the Docker name of its sandbox network, once every check has passed."""
    check_token_setting(settings)
    if not settings.launcher_token:
        logger.warning("LAUNCHER_TOKEN is not set: the door stays shut, and no sandbox can start")
    try:
        version = await runtime.engine_version()
    except DockerUnavailable:
        raise RuntimeError(
            f"The launcher cannot reach Docker at {settings.launcher_docker_url}: "
            "set DOCKER_SOCKET in .env to the Docker socket's path"
        ) from None
    project = await runtime.own_project()
    facts = await runtime.network(project, settings.launcher_network)
    if facts is None:
        raise RuntimeError(f"The network {settings.launcher_network} of project {project} does not exist")
    if not facts.internal:
        raise RuntimeError(f"The network {facts.name} must be internal")
    if not facts.isolated:
        raise RuntimeError(
            f"The network {facts.name} has an address on the Docker host, so sandboxes could reach the host's "
            f"services. Sandboxes need Docker Engine 28 or newer (this one is {version}); with it, run make down and "
            "make up to create the network again."
        )
    swept = await runtime.sweep(project)
    logger.info("Sandboxes left by an earlier start removed: %d.", swept)
    return project, facts.name
