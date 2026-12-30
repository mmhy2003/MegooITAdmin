"""A server's facts as lines of text: what each check gives, its order, and that the text is read back the same."""

import random

import pytest

from app.kb.fact_lines import build, lines_of, text_of

GIB = 1024**3
SYSTEM = {
    "os": "Debian GNU/Linux 12 (bookworm)",
    "kernel": "6.8.0-149-generic",
    "cpus": 4,
    "memory_bytes": int(15.6 * GIB),
    "disks": [{"mount": "/", "size_bytes": 100 * GIB}, {"mount": "/data", "size_bytes": int(1.8 * 1024 * GIB)}],
    "ports": [22, 80, 443],
}
CHECKS = {
    "system": SYSTEM,
    "containers": {"total": 2, "running": 1, "not_running": 1},
    "services": {
        "total": 60,
        "running": 41,
        "failed": 1,
        "failed_units": [{"unit": "nginx.service", "description": "A web server"}],
    },
    "updates": {
        "manager": "apt",
        "pending": 12,
        "security": 3,
        "reboot_required": False,
        "lists_refreshed_at": None,
    },
    "certificates": {
        "certificates": [
            {
                "port": 443,
                "subject": "CN=shop.example.com,O=Shop",
                "issuer": "CN=R11",
                "not_after": "2027-12-05T12:00:00Z",
                "fingerprint_sha256": "AA",
            },
            {
                "port": 8443,
                "subject": "O=Shop",
                "issuer": "CN=R11",
                "not_after": "2028-01-31T23:59:59Z",
                "fingerprint_sha256": "BB",
            },
        ]
    },
    "logins": {"failed_24h": 3, "top_sources": []},
}
CONTAINERS = [("shop-web-1", "nginx:1.27"), ("shop-db-1", "postgres:17")]


def test_a_full_server_has_a_line_for_each_fact_in_a_fixed_order():
    assert build(CHECKS, CONTAINERS) == [
        ("OS", "Debian GNU/Linux 12 (bookworm)"),
        ("Kernel", "6.8.0-149-generic"),
        ("CPUs", "4"),
        ("Memory", "15.6 GiB"),
        ("Disks", "/ 100.0 GiB; /data 1.8 TiB"),
        ("Listening TCP ports", "22, 80, 443"),
        ("Containers", "shop-db-1 (postgres:17), shop-web-1 (nginx:1.27)"),
        ("Services", "41 running, 1 failed (nginx.service)"),
        ("Pending updates", "12 (3 security), apt"),
        ("Certificates", "443 shop.example.com until 2027-12-05; 8443 O=Shop until 2028-01-31"),
    ]


def test_a_check_without_data_has_no_line():
    labels = ["OS", "Kernel", "CPUs", "Memory", "Disks", "Listening TCP ports"]

    assert [label for label, _ in build({"system": SYSTEM}, [])] == labels
    assert [label for label, _ in build({"system": SYSTEM, "services": None, "updates": None}, [])] == labels
    assert build({}, []) == []


def test_a_server_without_containers_disks_ports_or_certificates_has_no_line_of_them():
    bare = CHECKS | {"system": SYSTEM | {"disks": [], "ports": []}, "certificates": {"certificates": []}}

    labels = [label for label, _ in build(bare, [])]

    assert labels == ["OS", "Kernel", "CPUs", "Memory", "Services", "Pending updates"]


def test_the_first_30_containers_by_name_are_named_and_the_others_counted():
    names = [f"web-{number:02}" for number in range(35)]

    lines = dict(build({}, [(name, "nginx") for name in reversed(names)]))

    assert lines["Containers"] == ", ".join(f"{name} (nginx)" for name in names[:30]) + ", and 5 more"


@pytest.mark.parametrize(
    ("services", "value"),
    [
        ({"running": 41, "failed": 0, "failed_units": []}, "41 running, 0 failed"),
        # The check names 50 at most.
        (
            {"running": 9, "failed": 3, "failed_units": [{"unit": "a.service"}]},
            "9 running, 3 failed (a.service, and 2 more)",
        ),
        ({"running": 9, "failed": 1, "failed_units": []}, "9 running, 1 failed"),
    ],
)
def test_the_failed_services_are_named_as_far_as_the_check_knows_them(services, value):
    assert build({"services": services}, []) == [("Services", value)]


def test_updates_without_a_security_count_leave_it_out():
    assert build({"updates": {"manager": "dnf", "pending": 7, "security": None}}, []) == [("Pending updates", "7, dnf")]


@pytest.mark.parametrize(
    ("size", "text"),
    [(GIB // 2, "0.5 GiB"), (1023 * GIB, "1023.0 GiB"), (1024 * GIB, "1.0 TiB"), (2560 * GIB, "2.5 TiB")],
)
def test_a_size_is_in_gib_or_tib_with_one_decimal(size, text):
    assert dict(build({"system": SYSTEM | {"memory_bytes": size}}, []))["Memory"] == text


@pytest.mark.parametrize(
    ("subject", "name"),
    [
        ("O=Shop,CN=shop.example.com", "shop.example.com"),
        (r"O=Shop\,CN=not a name", r"O=Shop\,CN=not a name"),
        (r"CN=Shop\, Inc,O=Shop", r"Shop\, Inc"),
    ],
)
def test_a_certificate_goes_by_its_common_name_or_else_its_subject(subject, name):
    held = {"port": 443, "subject": subject, "not_after": "2027-12-05T12:00:00Z"}

    lines = build({"certificates": {"certificates": [held]}}, [])

    assert lines == [("Certificates", f"443 {name} until 2027-12-05")]


def test_a_name_with_a_new_line_stays_on_its_line():
    lines = build({"system": SYSTEM}, [("web\nOS: Windows", "nginx\u2028`latest`")])

    assert dict(lines)["Containers"] == "web OS: Windows (nginx 'latest')"
    assert text_of(lines).count("\n") == len(lines) - 1


def test_the_text_is_read_back_as_the_same_lines():
    lines = build(CHECKS, [*CONTAINERS, ("odd: name", "registry:5000/a: b")])

    assert text_of(lines).split("\n")[0] == "OS: Debian GNU/Linux 12 (bookworm)"
    assert "odd: name (registry:5000/a: b)" in dict(lines)["Containers"]
    assert lines_of(text_of(lines)) == lines
    assert lines_of(text_of([])) == []


def test_the_same_containers_give_the_same_text_in_any_order():
    containers = [(f"web-{number % 20}", f"nginx:{number}") for number in range(40)]
    text = text_of(build(CHECKS, containers))

    for seed in range(5):
        shuffled = random.Random(seed).sample(containers, len(containers))
        assert text_of(build(CHECKS, shuffled)) == text
