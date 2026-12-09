"""The gateway's own addresses, found from its aliases. Light on imports: the healthcheck reads them and must answer
within its timeout, so it never loads the gateway's app or litellm."""

import socket

CORE_ALIAS = "gateway-core"
SANDBOX_ALIAS = "gateway-sandbox"


def address_of(alias: str) -> str:
    """The gateway's own address on a network: its alias there resolved, as the callers resolve it."""
    return socket.gethostbyname(alias)
