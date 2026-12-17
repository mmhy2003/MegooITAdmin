"""The sandbox suite (PRD §7.2, §3.6), run by make test-security. Every agent on the launcher's list gets one fixed
shape: no mount, no device, no capability, no published port and no host namespace, a read-only root, a user other than
root, only /workspace, /tmp and the agent's home /home/agent as writable tmpfs, only the sandbox network, the image's
own entrypoint and the four MEGOO_* variables. Nothing the worker sends changes it but the container's labels, the relay
token and the model, however hostile the token and the model. The launcher's code loads nothing of the database or the
vault."""

import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from app.core.config import LauncherSettings
from app.launcher.agents import agent_list, image_of
from app.launcher.shape import HOME, WORKSPACE, sandbox_config

BACKEND = Path(__file__).resolve().parents[2]
NETWORK = "megooitadmin_sandbox"
SETTINGS = LauncherSettings(launcher_probe_agent=True)
ENV_NAMES = ["MEGOO_RELAY_URL", "MEGOO_RELAY_TOKEN", "MEGOO_GATEWAY_URL", "MEGOO_MODEL"]


def _config(agent: str, session_id: uuid.UUID, relay_token: str, model: str = "megoo-model") -> dict:
    image = image_of(SETTINGS, agent)
    assert image is not None
    return sandbox_config(
        SETTINGS,
        image=image,
        project="megooitadmin",
        network=NETWORK,
        agent=agent,
        session_id=session_id,
        relay_token=relay_token,
        model=model,
    )


@pytest.mark.parametrize("agent", sorted(agent_list(SETTINGS)))
def test_the_shape_holds_no_mount_device_capability_port_or_host_namespace(agent):
    config = _config(agent, uuid.uuid4(), "token")
    host = config["HostConfig"]

    for key in ("Binds", "Mounts", "Devices", "VolumesFrom", "PortBindings", "CapAdd"):
        assert not host[key], key
    assert not config["ExposedPorts"]
    assert host["CapDrop"] == ["ALL"]
    assert host["Privileged"] is False
    assert host["PublishAllPorts"] is False
    assert host["ReadonlyRootfs"] is True
    assert host["AutoRemove"] is True
    assert host["LogConfig"]["Type"] == "none"

    assert host["NetworkMode"] == NETWORK
    assert host["NetworkMode"] not in ("host", "none")
    assert not host["NetworkMode"].startswith("container:")
    for key in ("PidMode", "UTSMode", "UsernsMode"):
        assert host.get(key) != "host", key
    assert host["IpcMode"] == "private"

    assert "no-new-privileges:true" in host["SecurityOpt"]
    assert not any("unconfined" in option for option in host["SecurityOpt"])

    user = config["User"]
    assert user and user.split(":")[0] not in ("0", "root")

    assert set(host["Tmpfs"]) == {WORKSPACE, "/tmp", HOME}
    assert list(config["NetworkingConfig"]["EndpointsConfig"]) == [NETWORK]
    assert "Cmd" not in config
    assert "Entrypoint" not in config
    assert [entry.split("=", 1)[0] for entry in config["Env"]] == ENV_NAMES


def _diff(a, b, path=()):
    if isinstance(a, dict) and isinstance(b, dict):
        for key in a.keys() | b.keys():
            yield from _diff(a.get(key), b.get(key), (*path, key))
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for index, (x, y) in enumerate(zip(a, b, strict=True)):
            yield from _diff(x, y, (*path, index))
    elif a != b:
        yield path


def test_no_message_from_the_worker_changes_anything_but_the_name_the_labels_the_token_and_the_model():
    first = _config("probe", uuid.uuid4(), "a" * 40)
    hostile = "x\nMEGOO_GATEWAY_URL=http://db:5432\n$HOME ${PATH} $(id)"
    second = sandbox_config(
        SETTINGS,
        image=first["Image"],
        project="megooitadmin",
        network=NETWORK,
        agent="other",
        session_id=uuid.uuid4(),
        relay_token=hostile,
        model=hostile,
    )

    changed = list(_diff(first, second))
    assert changed
    assert all(path[0] == "Labels" or path in (("Env", 1), ("Env", 3)) for path in changed), changed
    assert len(second["Env"]) == 4
    assert second["Env"][1] == f"MEGOO_RELAY_TOKEN={hostile}"
    assert second["Env"][3] == f"MEGOO_MODEL={hostile}"


def test_the_launcher_imports_nothing_of_the_database_or_the_vault():
    code = (
        "import sys\n"
        "import app.launcher.shape, app.launcher.agents\n"
        "loaded = [m for m in sys.modules if m == 'sqlalchemy' or m.startswith(('sqlalchemy.', 'app.core.db',"
        " 'app.vault'))]\n"
        "print(','.join(loaded))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""
