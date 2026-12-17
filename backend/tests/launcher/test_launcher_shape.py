"""The launcher's agent list and a sandbox's fixed shape: the probe and the test agent are listed only when the checks
ask for them, an image's name is the settings' prefix, the list's name and the settings' tag, and the limits come from
the settings."""

import uuid

from app.core.config import LauncherSettings
from app.launcher.agents import AGENTS, agent_list, image_of
from app.launcher.shape import WORKSPACE, container_name, sandbox_config


def test_the_probe_is_listed_only_with_launcher_probe_agent():
    assert AGENTS == {}
    assert agent_list(LauncherSettings()) == {}
    assert agent_list(LauncherSettings(launcher_probe_agent=True)) == {"probe": "megooitadmin-probe-agent"}


def test_the_test_agent_is_listed_only_with_launcher_test_agent():
    assert "test" not in agent_list(LauncherSettings())
    assert agent_list(LauncherSettings(launcher_test_agent=True)) == {"test": "megooitadmin-test-agent"}
    local = LauncherSettings(launcher_test_agent=True, launcher_image_prefix="", launcher_image_tag="dev")
    assert image_of(local, "test") == "megooitadmin-test-agent:dev"


def test_an_image_is_the_prefix_the_name_and_the_tag():
    probe_on = LauncherSettings(launcher_probe_agent=True)
    assert image_of(probe_on, "probe") == "ghcr.io/mmhy2003/megooitadmin-probe-agent:latest"
    local = LauncherSettings(launcher_probe_agent=True, launcher_image_prefix="", launcher_image_tag="dev")
    assert image_of(local, "probe") == "megooitadmin-probe-agent:dev"
    assert image_of(probe_on, "nope") is None
    assert image_of(LauncherSettings(), "probe") is None


def test_a_sandbox_is_named_after_the_project_and_the_session():
    sid = uuid.uuid4()
    assert container_name("megooitadmin", sid) == f"megooitadmin-sandbox-{sid}"


def test_the_limits_come_from_the_settings():
    config = sandbox_config(
        LauncherSettings(),
        image="megooitadmin-probe-agent:dev",
        project="megooitadmin",
        network="megooitadmin_sandbox",
        agent="probe",
        session_id=uuid.uuid4(),
        relay_token="token",
    )
    host = config["HostConfig"]
    assert host["Memory"] == host["MemorySwap"] == 1024 * 1024 * 1024
    assert host["NanoCpus"] == 1_000_000_000
    assert host["PidsLimit"] == 256
    assert "size=256m" in host["Tmpfs"][WORKSPACE].split(",")


def test_other_limits_follow_the_settings():
    settings = LauncherSettings(launcher_memory_mb=512, launcher_cpus=0.5, launcher_pids=64, launcher_workspace_mb=32)
    config = sandbox_config(
        settings,
        image="i",
        project="p",
        network="n",
        agent="probe",
        session_id=uuid.uuid4(),
        relay_token="t",
    )
    host = config["HostConfig"]
    assert host["Memory"] == host["MemorySwap"] == 512 * 1024 * 1024
    assert host["NanoCpus"] == 500_000_000
    assert host["PidsLimit"] == 64
    assert "size=32m" in host["Tmpfs"][WORKSPACE].split(",")
