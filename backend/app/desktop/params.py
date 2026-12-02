"""What desktop a server offers, and the guacd parameters of a connection to it. Pure: no I/O.

A Windows server offers RDP at its own port; a Linux server offers VNC only when its connection settings name a
VNC port. Nothing else offers a desktop.

The parameters are built here, server-side, and never come from the browser. An RDP connection always asks for NLA
and accepts only the pinned certificate, by its SHA-256 fingerprint ("sha256:ab:cd:…", lowercase, as FreeRDP's
/cert:fingerprint takes it). The screen comes from the size alone. The clipboard is blocked both ways unless the
group allows it, and a shared drive is offered only one way: the desktop sees it, the browser neither uploads to it
nor downloads from it. guacd never records: the backend records the stream it carries, so no recording-* parameter
is ever sent.
"""

import hashlib
from typing import Literal

from app.desktop.guac import ScreenSize
from app.inventory.models import Server
from app.ssh.hostkeys import InvalidHostKey, certificate_der, is_certificate

DRIVE_NAME = "MegooITAdmin"

Protocol = Literal["rdp", "vnc"]


def desktop_protocol(server: Server) -> Protocol | None:
    if server.os == "windows":
        return "rdp"
    if server.os == "linux" and (server.connection_settings or {}).get("vnc_port") is not None:
        return "vnc"
    return None


def desktop_port(server: Server, protocol: Protocol) -> int:
    """The port the desktop listens on: the server's port for RDP, its VNC port for VNC."""
    return server.port if protocol == "rdp" else server.connection_settings["vnc_port"]


def cert_fingerprint_param(host_key: str) -> str:
    """guacd's cert-fingerprints value for an "x509 <base64 DER>" line. Raises InvalidHostKey (a ValueError)."""
    if not is_certificate(host_key):
        raise InvalidHostKey("Not a certificate line: expected \"x509 <base64>\"")
    return "sha256:" + hashlib.sha256(certificate_der(host_key)).digest().hex(":")


def connection_params(*, protocol: Protocol, server: Server, username: str | None, domain: str | None,
                      password: str, clipboard: bool, drive_path: str | None, size: ScreenSize) -> dict[str, str]:
    """guacd's parameters for this desktop. Raises InvalidHostKey when an RDP server has no pinned certificate."""
    params = {"hostname": server.address, "port": str(desktop_port(server, protocol))}
    if username is not None:
        params["username"] = username
    if protocol == "rdp" and domain is not None:
        params["domain"] = domain
    params["password"] = password
    if protocol == "rdp":
        params |= {
            "security": "nla",
            "ignore-cert": "false",
            "cert-fingerprints": cert_fingerprint_param(server.host_key or ""),
            "width": str(size.width),
            "height": str(size.height),
            "dpi": str(size.dpi),
            "resize-method": "display-update",
            "disable-audio": "true",
            "enable-audio-input": "false",
            "enable-printing": "false",
            "enable-touch": "false",
        }
        if drive_path is not None:
            params |= {
                "enable-drive": "true",
                "drive-path": drive_path,
                "drive-name": DRIVE_NAME,
                "create-drive-path": "false",
                "disable-download": "true",
                "disable-upload": "true",
            }
        else:
            params["enable-drive"] = "false"
    if not clipboard:
        params |= {"disable-copy": "true", "disable-paste": "true"}
    return params
