"""What desktop a server offers, and the guacd parameters of a connection to it. Pure: no I/O.

A Windows server offers RDP at its own port; a Linux server offers VNC only when its connection settings name a
VNC port. Nothing else offers a desktop.
"""

from typing import Literal

from app.inventory.models import Server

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
