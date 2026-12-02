import base64
import hashlib
from datetime import UTC, datetime, timedelta

import asyncssh
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.ssh.hostkeys import InvalidHostKey, fingerprint, is_certificate, key_type, openssh_line, parse


@pytest.fixture(scope="module")
def key() -> asyncssh.SSHKey:
    return asyncssh.generate_private_key("ssh-ed25519")


def test_the_fingerprint_is_the_sha256_one(key):
    line = openssh_line(key)
    assert fingerprint(line) == key.get_fingerprint("sha256")
    assert fingerprint(line).startswith("SHA256:")


def test_the_key_type_is_read_from_the_line(key):
    assert key_type(openssh_line(key)) == "ssh-ed25519"


def test_the_line_has_no_comment(key):
    assert len(openssh_line(key).split()) == 2


def test_a_comment_does_not_change_the_fingerprint(key):
    line = openssh_line(key)
    assert fingerprint(f"{line} root@server\n") == fingerprint(line)


@pytest.mark.parametrize("line", ["not a key", "ssh-ed25519 AAAA"])
def test_a_line_that_is_not_a_key_is_refused(line):
    with pytest.raises(InvalidHostKey):
        parse(line)


@pytest.fixture(scope="module")
def der() -> bytes:
    """A self-signed certificate, as an RDP server serves one."""
    private = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "desktop")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=1))
        .sign(private, hashes.SHA256())
    )
    return certificate.public_bytes(serialization.Encoding.DER)


def test_a_certificate_line_has_the_sha256_of_its_der(der):
    line = "x509 " + base64.b64encode(der).decode()
    digest = hashlib.sha256(der).hexdigest().upper()
    assert fingerprint(line) == "SHA256:" + ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))
    assert key_type(line) == "x509"
    assert is_certificate(line)


def test_an_ssh_line_is_not_a_certificate(key):
    assert not is_certificate(openssh_line(key))


@pytest.mark.parametrize("line", ["x509 not-base64!", "x509 ", "x509"])
def test_a_certificate_line_that_is_not_base64_is_refused(line):
    with pytest.raises(InvalidHostKey):
        fingerprint(line)
