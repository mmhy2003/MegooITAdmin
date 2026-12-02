"""An RDP server's TLS certificate, read by the backend itself, without signing in.

The backend connects, sends a TPKT + X.224 Connection Request that asks for TLS or CredSSP (requestedProtocols 0x3),
and reads the Connection Confirm. Its RDP_NEG_RSP (type 0x02, at offset 11) names the protocol the server chose; for
TLS (1) or CredSSP (2) the connection turns into TLS, which starts with the server's certificate. The backend takes
it without checking it, as the certificate is what an Owner pins, then closes the connection: no credential is sent.

The certificate is kept as a host key line, "x509 <base64 DER>" (see app.ssh.hostkeys).
"""

import asyncio
import base64
import contextlib
import ssl
from datetime import datetime
from typing import Literal

from cryptography import x509

from app.ssh.hostkeys import certificate_der

CONNECTION_REQUEST = bytes.fromhex("030000130ee000000000000100080003000000")
TPKT_VERSION = 0x03
MAX_CONFIRM = 1024
NEG_RSP = 0x02
TLS_PROTOCOLS = {1, 2}
CLOSE_TIMEOUT = 1.0


class CertificateUnavailable(Exception):
    """No certificate: the server could not be reached (unreachable), or did not answer as an RDP server with TLS
    (rdp_error)."""

    def __init__(self, reason: Literal["unreachable", "rdp_error"]) -> None:
        super().__init__(reason)
        self.reason = reason


def _selected_protocol(confirm: bytes) -> int:
    """The selectedProtocol of the Connection Confirm's RDP_NEG_RSP. confirm is the whole TPKT packet."""
    if len(confirm) < 19 or confirm[11] != NEG_RSP:
        raise CertificateUnavailable("rdp_error")
    return int.from_bytes(confirm[15:19], "little")


async def _read_confirm(reader: asyncio.StreamReader) -> bytes:
    header = await reader.readexactly(4)
    length = int.from_bytes(header[2:4], "big")
    if header[0] != TPKT_VERSION or not 4 < length <= MAX_CONFIRM:
        raise CertificateUnavailable("rdp_error")
    return header + await reader.readexactly(length - 4)


def _tls_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(writer.wait_closed(), CLOSE_TIMEOUT)


async def _read_certificate(address: str, port: int) -> str:
    try:
        reader, writer = await asyncio.open_connection(address, port)
    except OSError as error:
        raise CertificateUnavailable("unreachable") from error
    try:
        writer.write(CONNECTION_REQUEST)
        await writer.drain()
        if _selected_protocol(await _read_confirm(reader)) not in TLS_PROTOCOLS:
            raise CertificateUnavailable("rdp_error")
        try:
            await writer.start_tls(_tls_context())
        except (ssl.SSLError, ConnectionError) as error:
            raise CertificateUnavailable("rdp_error") from error
        tls = writer.get_extra_info("ssl_object")
        der = tls.getpeercert(binary_form=True) if tls else None
        if not der:
            raise CertificateUnavailable("rdp_error")
        return "x509 " + base64.b64encode(der).decode()
    except asyncio.IncompleteReadError as error:
        raise CertificateUnavailable("rdp_error") from error
    except OSError as error:
        raise CertificateUnavailable("unreachable") from error
    finally:
        await _close(writer)


async def fetch_certificate(address: str, port: int, *, timeout: float = 10.0) -> str:
    """The certificate the RDP server at address:port serves, as "x509 <base64 DER>". Raises CertificateUnavailable."""
    try:
        async with asyncio.timeout(timeout):
            return await _read_certificate(address, port)
    except TimeoutError as error:
        raise CertificateUnavailable("unreachable") from error


def certificate_info(line: str) -> tuple[str, datetime]:
    """The subject (RFC 4514) and the end of validity (UTC) of an "x509 <base64 DER>" line."""
    certificate = x509.load_der_x509_certificate(certificate_der(line))
    return certificate.subject.rfc4514_string(), certificate.not_valid_after_utc
