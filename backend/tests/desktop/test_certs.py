"""Reading an RDP server's certificate, against the fake desktop of the test set."""

import asyncio
import socket
import time
from datetime import UTC, datetime

import pytest

from app.desktop.certs import CertificateUnavailable, certificate_info, fetch_certificate
from app.ssh.hostkeys import fingerprint, key_type


def same_fingerprint(line: str, expected: str) -> bool:
    """fingerprint() says "SHA256:AB:…", the fake desktop "sha256:ab:…"."""
    return fingerprint(line).lower() == expected.lower()


async def test_the_certificate_is_the_one_the_server_serves(fake_desktop):
    line = await fetch_certificate(fake_desktop.host, fake_desktop.rdp_port)
    assert line.startswith("x509 ")
    assert key_type(line) == "x509"
    assert same_fingerprint(line, fake_desktop.fingerprint())


async def test_the_certificate_has_a_subject_and_is_valid_for_a_while(fake_desktop):
    subject, not_after = certificate_info(await fetch_certificate(fake_desktop.host, fake_desktop.rdp_port))
    assert subject
    assert not_after.tzinfo is not None
    assert not_after > datetime.now(UTC)


async def test_a_vnc_port_is_not_an_rdp_server(fake_desktop):
    with pytest.raises(CertificateUnavailable) as caught:
        await fetch_certificate(fake_desktop.host, fake_desktop.vnc_port, timeout=5.0)
    assert caught.value.reason == "rdp_error"


async def test_a_closed_port_is_unreachable():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    started = time.monotonic()
    with pytest.raises(CertificateUnavailable) as caught:
        await fetch_certificate("127.0.0.1", port, timeout=5.0)
    assert caught.value.reason == "unreachable"
    assert time.monotonic() - started < 2.0


async def test_a_server_that_never_answers_is_unreachable_within_the_timeout():
    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        started = time.monotonic()
        with pytest.raises(CertificateUnavailable) as caught:
            await fetch_certificate("127.0.0.1", port, timeout=0.5)
        assert caught.value.reason == "unreachable"
        assert time.monotonic() - started < 2.0
    finally:
        server.close()
        await server.wait_closed()


async def test_a_new_certificate_is_read_once_the_server_serves_it(fake_desktop):
    before = await fetch_certificate(fake_desktop.host, fake_desktop.rdp_port)
    fake_desktop.swap_certificate()
    after = await fetch_certificate(fake_desktop.host, fake_desktop.rdp_port)
    assert fingerprint(after) != fingerprint(before)
    assert same_fingerprint(after, fake_desktop.fingerprint())
