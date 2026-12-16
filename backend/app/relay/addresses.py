"""The relay's own address, found from its alias on the sandbox network. Light on imports: the healthcheck reads it and
must answer within its timeout, so it never loads the relay's app."""

import socket

RELAY_ALIAS = "model-relay"


def address_of(alias: str) -> str:
    """The relay's own address on a network: its alias there resolved, as the sandboxes resolve it."""
    return socket.gethostbyname(alias)
