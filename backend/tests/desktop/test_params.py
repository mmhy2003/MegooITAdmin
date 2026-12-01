"""The guacd parameters of an RDP or VNC connection, built from the server, the account and the policy."""

import base64
import hashlib

import pytest

from app.desktop.guac import ScreenSize
from app.desktop.params import DRIVE_NAME, cert_fingerprint_param, connection_params, desktop_protocol
from app.inventory.models import Server

DER = b"0\x82\x01\x0a not really a certificate, but its bytes"
CERTIFICATE_LINE = "x509 " + base64.b64encode(DER).decode()
FINGERPRINT = "sha256:" + ":".join(f"{byte:02x}" for byte in hashlib.sha256(DER).digest())
SIZE = ScreenSize(1280, 720, 96)


def windows(**settings) -> Server:
    return Server(name="win-01", address="10.0.0.5", port=3390, os="windows", host_key=CERTIFICATE_LINE,
                  connection_settings=settings)


def linux(**settings) -> Server:
    return Server(name="lin-01", address="10.0.0.6", port=22, os="linux", host_key="ssh-ed25519 AAAA",
                  connection_settings=settings)


def rdp(**overrides) -> dict[str, str]:
    arguments = {"protocol": "rdp", "server": windows(), "username": "Administrator", "domain": None,
                 "password": "s3cret", "clipboard": False, "drive_path": None, "size": SIZE}
    return connection_params(**(arguments | overrides))


def vnc(**overrides) -> dict[str, str]:
    arguments = {"protocol": "vnc", "server": linux(vnc_port=5901), "username": None, "domain": None,
                 "password": "vncpass", "clipboard": False, "drive_path": None, "size": SIZE}
    return connection_params(**(arguments | overrides))


def test_rdp_has_every_parameter_with_its_value():
    assert rdp() == {
        "hostname": "10.0.0.5",
        "port": "3390",
        "username": "Administrator",
        "password": "s3cret",
        "security": "nla",
        "ignore-cert": "false",
        "cert-fingerprints": FINGERPRINT,
        "width": "1280",
        "height": "720",
        "dpi": "96",
        "resize-method": "display-update",
        "disable-audio": "true",
        "enable-audio-input": "false",
        "enable-printing": "false",
        "enable-touch": "false",
        "enable-drive": "false",
        "disable-copy": "true",
        "disable-paste": "true",
    }


def test_rdp_always_asks_for_nla_and_checks_the_pinned_certificate():
    params = rdp(clipboard=True, drive_path="/drives/abc", domain="CORP")
    assert (params["security"], params["ignore-cert"], params["cert-fingerprints"]) == ("nla", "false", FINGERPRINT)


def test_the_fingerprint_is_the_sha256_of_the_der_in_lowercase_hex_pairs():
    assert cert_fingerprint_param(CERTIFICATE_LINE) == FINGERPRINT
    assert FINGERPRINT == FINGERPRINT.lower()
    assert len(FINGERPRINT.removeprefix("sha256:").split(":")) == 32


def test_an_ssh_key_is_not_a_certificate():
    with pytest.raises(ValueError):
        cert_fingerprint_param("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl")


@pytest.mark.parametrize("build", [rdp, vnc])
def test_nothing_is_ever_recorded_by_guacd(build):
    params = build(clipboard=True, drive_path="/drives/abc") if build is rdp else build(clipboard=True)
    assert not [name for name in params if name.startswith("recording-")]


def test_rdp_with_a_drive_shares_it_one_way_without_creating_it():
    params = rdp(drive_path="/drives/abc")
    assert {name: params[name] for name in (
        "enable-drive", "drive-path", "drive-name", "create-drive-path", "disable-download", "disable-upload")} == {
        "enable-drive": "true",
        "drive-path": "/drives/abc",
        "drive-name": DRIVE_NAME,
        "create-drive-path": "false",
        "disable-download": "true",
        "disable-upload": "true",
    }
    assert DRIVE_NAME == "MegooITAdmin"


def test_rdp_without_a_drive_has_none():
    params = rdp()
    assert params["enable-drive"] == "false"
    assert not {"drive-path", "drive-name", "create-drive-path"} & params.keys()


@pytest.mark.parametrize("build", [rdp, vnc])
def test_the_clipboard_is_blocked_both_ways_unless_allowed(build):
    blocked = build(clipboard=False)
    assert (blocked["disable-copy"], blocked["disable-paste"]) == ("true", "true")
    assert not {"disable-copy", "disable-paste"} & build(clipboard=True).keys()


def test_the_domain_is_sent_only_when_set():
    assert "domain" not in rdp(domain=None)
    assert rdp(domain="CORP")["domain"] == "CORP"


def test_vnc_has_its_address_port_and_password_only():
    assert vnc() == {
        "hostname": "10.0.0.6",
        "port": "5901",
        "password": "vncpass",
        "disable-copy": "true",
        "disable-paste": "true",
    }


def test_vnc_sends_a_username_only_when_there_is_one():
    assert "username" not in vnc(username=None)
    assert vnc(username="megoo")["username"] == "megoo"


def test_vnc_has_no_security_certificate_or_drive_parameter():
    params = vnc(clipboard=True, username="megoo")
    forbidden = {"security", "ignore-cert", "cert-fingerprints", "enable-drive", "drive-path", "drive-name"}
    assert not forbidden & params.keys()


def test_the_screen_comes_only_from_the_size():
    params = rdp(server=windows(width=4000, height=3000, dpi=300), size=ScreenSize(1024, 768, 120))
    assert (params["width"], params["height"], params["dpi"]) == ("1024", "768", "120")


@pytest.mark.parametrize(("server", "expected"), [
    (windows(), "rdp"),
    (linux(vnc_port=5901), "vnc"),
    (linux(), None),
])
def test_the_desktop_a_server_offers(server, expected):
    assert desktop_protocol(server) == expected
