"""A sandbox's one fixed shape. Only the image, the names, the labels, the relay token and the model change between
sandboxes: no mount, no device, no capability, no published port, no host namespace, a read-only root, an empty
/workspace and an empty agent's home, /home/agent, in memory, where the agent keeps its settings and runs its temp
files."""

import re
from uuid import UUID

from app.core.config import LauncherSettings

SANDBOX_USER = "65534:65534"
WORKSPACE = "/workspace"
RELAY_URL = "http://model-relay:8400"
GATEWAY_URL = "http://gateway-sandbox:8200"
# The launcher's own label on each sandbox; its value is the Compose project.
LABEL = "megooitadmin.sandbox"
# A profile's model: one letter or digit, then up to 199 of letters, digits and . _ : / @ + -. None of these needs
# escaping in a quoted JSON or YAML string, so a start script writes it as it is.
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")
HOME = "/home/agent"


def model_ok(value: object) -> bool:
    return isinstance(value, str) and MODEL.fullmatch(value) is not None


def container_name(project: str, session_id: UUID) -> str:
    return f"{project}-sandbox-{session_id}"


def sandbox_config(
    settings: LauncherSettings,
    *,
    image: str,
    project: str,
    network: str,
    agent: str,
    session_id: UUID,
    relay_token: str,
    model: str,
) -> dict:
    # No Cmd and no Entrypoint: the image's own entrypoint runs.
    mem = settings.launcher_memory_mb * 1024 * 1024
    return {
        "Image": image,
        "User": SANDBOX_USER,
        "WorkingDir": WORKSPACE,
        "Env": [
            f"MEGOO_RELAY_URL={RELAY_URL}",
            f"MEGOO_RELAY_TOKEN={relay_token}",
            f"MEGOO_GATEWAY_URL={GATEWAY_URL}",
            f"MEGOO_MODEL={model}",
        ],
        "Labels": {LABEL: project, "megooitadmin.session": str(session_id), "megooitadmin.agent": agent},
        "AttachStdin": True,
        "AttachStdout": True,
        "AttachStderr": True,
        "OpenStdin": True,
        "StdinOnce": False,
        "Tty": False,
        "ExposedPorts": {},
        "HostConfig": {
            "NetworkMode": network,
            "ReadonlyRootfs": True,
            "Privileged": False,
            "PublishAllPorts": False,
            "PortBindings": {},
            "Binds": [],
            "Mounts": [],
            "Devices": [],
            "VolumesFrom": [],
            "Tmpfs": {
                WORKSPACE: f"rw,nosuid,nodev,size={settings.launcher_workspace_mb}m,mode=1777",
                "/tmp": "rw,nosuid,nodev,noexec,size=64m,mode=1777",
                # The agent's home: files may run there, unlike /tmp.
                HOME: f"rw,nosuid,nodev,exec,size={settings.launcher_home_mb}m,uid=65534,gid=65534,mode=0700",
            },
            "CapDrop": ["ALL"],
            "CapAdd": [],
            "SecurityOpt": ["no-new-privileges:true"],
            "Memory": mem,
            "MemorySwap": mem,
            "NanoCpus": int(settings.launcher_cpus * 1e9),
            "PidsLimit": settings.launcher_pids,
            "IpcMode": "private",
            "CgroupnsMode": "private",
            "Init": True,
            "LogConfig": {"Type": "none", "Config": {}},
            "AutoRemove": True,
        },
        "NetworkingConfig": {"EndpointsConfig": {network: {}}},
    }
