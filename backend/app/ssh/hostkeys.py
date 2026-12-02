"""Host keys as OpenSSH lines ("ssh-ed25519 AAAA…"), their SHA256 fingerprints and their types.

An RDP server's pinned certificate is kept as a line too: "x509 <base64 DER>". Its fingerprint is the SHA-256 of the
DER as uppercase hex pairs joined by ":", and its type is "x509".
"""

import base64
import binascii
import hashlib

import asyncssh

CERTIFICATE = "x509"


class InvalidHostKey(ValueError):
    """The line is not an OpenSSH public key."""


def parse(line: str) -> asyncssh.SSHKey:
    try:
        return asyncssh.import_public_key(line.strip())
    except Exception as error:
        raise InvalidHostKey(f"Not an SSH public key: {error}") from error


def openssh_line(key: asyncssh.SSHKey) -> str:
    """The key's type and data, without a comment."""
    return " ".join(key.export_public_key("openssh").decode().split()[:2])


def is_certificate(line: str) -> bool:
    """Whether the line is an RDP server's certificate rather than an SSH key."""
    return line.split(maxsplit=1)[:1] == [CERTIFICATE]


def certificate_der(line: str) -> bytes:
    """The DER of an "x509 <base64>" line."""
    parts = line.split()
    if len(parts) != 2:
        raise InvalidHostKey("Not a certificate line: expected \"x509 <base64>\"")
    try:
        der = base64.b64decode(parts[1], validate=True)
    except binascii.Error as error:
        raise InvalidHostKey(f"Not a certificate line: {error}") from error
    if not der:
        raise InvalidHostKey("Not a certificate line: no certificate")
    return der


def fingerprint(line: str) -> str:
    """"SHA256:…", as ssh-keygen -lf shows it; for a certificate, "SHA256:" and uppercase hex pairs."""
    if is_certificate(line):
        return "SHA256:" + hashlib.sha256(certificate_der(line)).digest().hex(":").upper()
    return parse(line).get_fingerprint("sha256")


def key_type(line: str) -> str:
    if is_certificate(line):
        certificate_der(line)
        return CERTIFICATE
    algorithm = parse(line).get_algorithm()
    return algorithm.decode() if isinstance(algorithm, bytes) else algorithm
