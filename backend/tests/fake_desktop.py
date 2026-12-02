"""The fake desktop of the test set (tools/fake-desktop): an X screen served over RDP with NLA by FreeRDP's shadow
server and over VNC by x11vnc, never a real server. guacd shares its network, so the desktop's ports are the same
numbers inside and out, and guacd reaches them at 127.0.0.1 as the backend does.

USER and PASSWORD sign in over RDP, VNC_PASSWORD over VNC: throwaway values of the fixture.
"""

import os
import subprocess
from dataclasses import dataclass

import pytest
from conftest import RUN_TESTS

USER = "desk"
PASSWORD = "desk-password-1"
VNC_PASSWORD = "vnc-pass"
CERTIFICATE = "/root/.config/freerdp/shadow/shadow.crt"


@dataclass(frozen=True)
class FakeDesktop:
    host: str
    rdp_port: int
    vnc_port: int
    guacd_port: int
    container: str

    def exec(self, *args: str, input: str | None = None) -> subprocess.CompletedProcess[str]:
        """Runs a command in the container as root, with DISPLAY=:0."""
        return subprocess.run(
            ["docker", "exec", "-i", "-e", "DISPLAY=:0", self.container, *args],
            input=input,
            text=True,
            capture_output=True,
            timeout=60,
        )

    def fingerprint(self) -> str:
        """The SHA-256 fingerprint of the certificate the shadow server serves, as "sha256:" and lowercase hex pairs
        joined by ":", the form of guacd's cert-fingerprints."""
        result = self.exec("openssl", "x509", "-in", CERTIFICATE, "-noout", "-fingerprint", "-sha256")
        assert result.returncode == 0, result.stderr
        return "sha256:" + result.stdout.strip().split("=", 1)[1].lower()

    def swap_certificate(self) -> None:
        """A new self-signed certificate, served once this returns."""
        result = self.exec("swap-certificate")
        assert result.returncode == 0, result.stdout + result.stderr

    def clipboard(self) -> str:
        """The text on the screen's clipboard."""
        result = self.exec("xclip", "-selection", "clipboard", "-o")
        assert result.returncode == 0, result.stderr
        return result.stdout

    def set_clipboard(self, text: str) -> None:
        """Puts this text on the screen's clipboard. xclip stays in the background to serve it."""
        result = self.exec("sh", "-c", "xclip -selection clipboard -i > /dev/null 2>&1", input=text)
        assert result.returncode == 0, result.stderr


def container_of(service: str) -> str:
    """The container of this service in this run's test set."""
    project = os.environ.get("MEGOO_SERVICES_PROJECT")
    if not project:
        pytest.fail(f"MEGOO_SERVICES_PROJECT is not set. Run the suite as: {RUN_TESTS}")
    found = subprocess.run(
        [
            "docker",
            "ps",
            "-q",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            f"label=com.docker.compose.service={service}",
        ],
        text=True,
        capture_output=True,
        timeout=60,
    )
    container = found.stdout.strip()
    if found.returncode != 0 or not container:
        pytest.fail(
            f"The {service} of {project} is not running ({found.stderr.strip()}). Run the suite as: {RUN_TESTS}"
        )
    return container


def start() -> FakeDesktop:
    """Finds the fake desktop of this run's test set."""
    ports = {name: os.environ.get(name) for name in ("RDP_PORT", "VNC_PORT", "TEST_GUACD_PORT")}
    for name, value in ports.items():
        if not value:
            pytest.fail(f"{name} is not set. Run the suite as: {RUN_TESTS}")
    return FakeDesktop(
        host="127.0.0.1",
        rdp_port=int(ports["RDP_PORT"]),
        vnc_port=int(ports["VNC_PORT"]),
        guacd_port=int(ports["TEST_GUACD_PORT"]),
        container=container_of("fake-desktop"),
    )
