"""What the relay forwards and where: the paths it accepts, the headers it sends and receives, the addresses it refuses.

Everything here is pure but `UpstreamGuard.address_for`, which resolves a name once, and `from_proc`, which reads the
relay's own routes. The relay connects to the address the guard gave, so a name cannot resolve to another one later.
"""

import asyncio
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from urllib.parse import unquote

CREDENTIAL_HEADERS = ("x-api-key", "api-key", "x-goog-api-key")

HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)

NOT_SENT = HOP_BY_HOP | {"authorization", *CREDENTIAL_HEADERS, "cookie", "host", "content-length", "accept-encoding"}
NOT_RETURNED = HOP_BY_HOP | {"content-length", "set-cookie"}

ROUTES = Path("/proc/net/route")

Headers = Iterable[tuple[bytes, bytes]]


class NotAllowed(Exception):
    """The API base's host resolves to an address the relay must never reach."""


class Unresolved(Exception):
    """The API base's host does not resolve."""


def check_path(raw_path: bytes) -> bool:
    """Whether a path stays a path under the API base once appended to it."""
    try:
        path = raw_path.decode("ascii")
    except UnicodeDecodeError:
        return False
    lowered = path.lower()
    if not path.startswith("/") or "//" in path or "\\" in path or "%2f" in lowered or "%5c" in lowered:
        return False
    decoded = unquote(path)
    if "://" in decoded or "\\" in decoded:
        return False
    return not any(segment in (".", "..") for segment in decoded.split("/"))


def _decoded(headers: Headers) -> list[tuple[str, str]]:
    return [(name.decode("latin-1").lower(), value.decode("latin-1")) for name, value in headers]


def credential_of(headers: Headers) -> tuple[str, str] | None:
    """The header the sandbox's token came in and the token: `Authorization: Bearer` first, then an API key header."""
    found = dict(_decoded(headers))
    authorization = found.get("authorization", "")
    if authorization[:7].lower() == "bearer " and authorization[7:].strip():
        return "authorization", authorization[7:].strip()
    for name in CREDENTIAL_HEADERS:
        if found.get(name, "").strip():
            return name, found[name].strip()
    return None


def outgoing_headers(headers: list[tuple[bytes, bytes]], header_name: str, key: str) -> list[tuple[str, str]]:
    """The sandbox's headers without its credentials, cookies or hop headers, and the real key in `header_name`.
    The provider is asked for an uncompressed answer (`Accept-Encoding: identity`), so the relay can read its usage."""
    kept = [(name, value) for name, value in _decoded(headers) if name not in NOT_SENT]
    key_header = (header_name, f"Bearer {key}" if header_name == "authorization" else key)
    return [*kept, key_header, ("accept-encoding", "identity")]


def response_headers(headers: Headers) -> list[tuple[str, str]]:
    """The provider's headers without its hop headers, its length or its cookies."""
    return [(name, value) for name, value in _decoded(headers) if name not in NOT_RETURNED]


def _address(little_endian_hex: str) -> IPv4Address:
    return IPv4Address(int(little_endian_hex, 16).to_bytes(4, "little"))


def internal_networks(route_text: str) -> list[IPv4Network]:
    """The connected networks of every interface but the default route's, then the default route's gateway: on a Docker
    network it is the Docker host's address. From the text of /proc/net/route."""
    rows = [line.split() for line in route_text.splitlines()[1:] if line.strip()]
    routes = [(row[0], _address(row[1]), _address(row[2]), _address(row[7])) for row in rows]
    defaults = [
        (iface, gateway) for iface, destination, gateway, mask in routes if int(destination) == 0 and int(mask) == 0
    ]
    way_out = {iface for iface, _ in defaults}
    networks: list[IPv4Network] = []
    for iface, destination, gateway, mask in routes:
        if iface in way_out or int(gateway) != 0 or int(mask) == 0:
            continue
        network = IPv4Network(f"{destination}/{mask}", strict=False)
        if network not in networks:
            networks.append(network)
    for _, gateway in defaults:
        network = IPv4Network(f"{gateway}/32")
        if int(gateway) != 0 and network not in networks:
            networks.append(network)
    return networks


@dataclass
class UpstreamGuard:
    internal: list[IPv4Network]
    allow_loopback: bool = False

    def allowed(self, address: IPv4Address) -> bool:
        if address.is_loopback:
            return self.allow_loopback
        if address.is_link_local or address.is_unspecified or address.is_multicast or address.is_reserved:
            return False
        return not any(address in network for network in self.internal)

    async def address_for(self, host: str, port: int) -> IPv4Address:
        """The one address the relay may connect to for this host; every answer of the lookup must be allowed."""
        try:
            answers = await asyncio.get_running_loop().getaddrinfo(
                host, port, family=socket.AF_INET, type=socket.SOCK_STREAM
            )
        except (OSError, UnicodeError) as error:
            raise Unresolved(host) from error
        addresses = [IPv4Address(answer[4][0]) for answer in answers]
        if not addresses:
            raise Unresolved(host)
        if not all(self.allowed(address) for address in addresses):
            raise NotAllowed(host)
        return addresses[0]

    @classmethod
    def from_proc(cls) -> "UpstreamGuard":
        return cls(internal_networks(ROUTES.read_text()))
