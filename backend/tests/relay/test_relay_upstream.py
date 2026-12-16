"""The relay's pure helpers: which paths it forwards, which headers it sends and the networks it never reaches."""

from ipaddress import IPv4Address, IPv4Network

import pytest

from app.relay import upstream


@pytest.mark.parametrize("path", [b"/v1/messages", b"/chat/completions", b"/v1beta/models/x:streamGenerateContent"])
def test_a_provider_path_is_accepted(path):
    assert upstream.check_path(path)


@pytest.mark.parametrize(
    "path", [b"//evil", b"/a/../b", b"/a/%2e%2e/b", b"/a%2Fb", b"/a%2fb", b"/a\\b", b"/a%5Cb", b"/http://x", b"/./a"]
)
def test_a_path_that_could_leave_the_api_base_is_refused(path):
    assert not upstream.check_path(path)


def _raw(*pairs):
    return [(name.encode(), value.encode()) for name, value in pairs]


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (_raw(("Authorization", "Bearer TOKEN")), ("authorization", "TOKEN")),
        (_raw(("authorization", "bearer TOKEN")), ("authorization", "TOKEN")),
        (_raw(("X-Api-Key", "TOKEN")), ("x-api-key", "TOKEN")),
        (_raw(("api-key", "TOKEN")), ("api-key", "TOKEN")),
        (_raw(("x-goog-api-key", "TOKEN")), ("x-goog-api-key", "TOKEN")),
    ],
)
def test_the_token_comes_from_any_of_the_four_styles(headers, expected):
    assert upstream.credential_of(headers) == expected


def test_no_credential_header_gives_none():
    assert upstream.credential_of(_raw(("content-type", "application/json"))) is None


def test_a_basic_authorization_gives_none():
    assert upstream.credential_of(_raw(("authorization", "Basic x"))) is None


def test_an_empty_bearer_gives_none():
    assert upstream.credential_of(_raw(("authorization", "Bearer "))) is None


SENT = _raw(
    ("Authorization", "Bearer TOKEN"),
    ("x-api-key", "TOKEN"),
    ("api-key", "TOKEN"),
    ("x-goog-api-key", "TOKEN"),
    ("proxy-authorization", "Basic x"),
    ("cookie", "a=b"),
    ("host", "model-relay:8400"),
    ("content-length", "12"),
    ("connection", "keep-alive"),
    ("keep-alive", "timeout=5"),
    ("te", "trailers"),
    ("trailer", "x"),
    ("transfer-encoding", "chunked"),
    ("upgrade", "h2c"),
    ("content-type", "application/json"),
    ("anthropic-version", "2023-06-01"),
    ("accept", "text/event-stream"),
    ("Accept-Encoding", "gzip, br"),
)


def test_every_credential_and_hop_header_is_removed_the_key_goes_back_and_no_compression_is_asked_for():
    assert upstream.outgoing_headers(SENT, "x-api-key", "KEY") == [
        ("content-type", "application/json"),
        ("anthropic-version", "2023-06-01"),
        ("accept", "text/event-stream"),
        ("x-api-key", "KEY"),
        ("accept-encoding", "identity"),
    ]


def test_the_key_goes_back_as_a_bearer_for_authorization():
    headers = upstream.outgoing_headers(SENT, "authorization", "KEY")
    assert headers[-2] == ("authorization", "Bearer KEY")
    assert [name for name, _ in headers] == [
        "content-type",
        "anthropic-version",
        "accept",
        "authorization",
        "accept-encoding",
    ]


def test_the_answer_loses_its_hop_headers_its_length_and_its_cookies():
    answer = _raw(
        ("Transfer-Encoding", "chunked"),
        ("connection", "close"),
        ("content-length", "40"),
        ("set-cookie", "a=b"),
        ("content-type", "text/event-stream"),
        ("content-encoding", "gzip"),
    )
    assert upstream.response_headers(answer) == [("content-type", "text/event-stream"), ("content-encoding", "gzip")]


HEADER = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\t\t\n"


def _route(iface, destination, gateway, mask):
    return f"{iface}\t{destination}\t{gateway}\t0003\t0\t0\t0\t{mask}\t0\t0\t0\t\t\n"


ROUTES = (
    HEADER
    + _route("eth0", "00000000", "01001EAC", "00000000")  # default via 172.30.0.1
    + _route("eth0", "00001EAC", "00000000", "0000FFFF")  # 172.30.0.0/16
    + _route("eth1", "000014AC", "00000000", "0000FFFF")  # 172.20.0.0/16
    + _route("eth2", "0000050A","00000000", "00FFFFFF")  # 10.5.0.0/24
)


def test_the_networks_are_every_connected_route_but_the_way_out_and_the_way_outs_gateway():
    assert upstream.internal_networks(ROUTES) == [
        IPv4Network("172.20.0.0/16"),
        IPv4Network("10.5.0.0/24"),
        IPv4Network("172.30.0.1/32"),
    ]


def test_the_way_outs_gateway_is_refused_but_its_other_addresses_are_not():
    # On relay_egress the gateway is the Docker host's address: through it the relay would reach the host's services.
    guard = upstream.UpstreamGuard(upstream.internal_networks(ROUTES))
    assert not guard.allowed(IPv4Address("172.30.0.1"))
    assert guard.allowed(IPv4Address("172.30.0.9"))


def test_without_a_default_route_every_connected_network_is_internal():
    routes = HEADER + "".join(ROUTES.splitlines(keepends=True)[2:])
    assert upstream.internal_networks(routes) == [
        IPv4Network("172.30.0.0/16"),
        IPv4Network("172.20.0.0/16"),
        IPv4Network("10.5.0.0/24"),
    ]


GUARD = upstream.UpstreamGuard([IPv4Network("172.20.0.0/16"), IPv4Network("10.5.0.0/24")])


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1", "172.20.3.4"])
def test_an_address_the_relay_must_never_reach_is_refused(address):
    assert not GUARD.allowed(IPv4Address(address))


@pytest.mark.parametrize("address", ["172.30.0.9", "203.0.113.7"])
def test_an_address_on_the_way_out_is_allowed(address):
    assert GUARD.allowed(IPv4Address(address))


def test_loopback_is_allowed_only_when_asked_for():
    guard = upstream.UpstreamGuard([], allow_loopback=True)
    assert guard.allowed(IPv4Address("127.0.0.1"))


async def test_a_name_that_resolves_to_loopback_is_not_allowed():
    with pytest.raises(upstream.NotAllowed):
        await GUARD.address_for("localhost", 443)


async def test_a_name_that_does_not_resolve_is_unresolved():
    with pytest.raises(upstream.Unresolved):
        await GUARD.address_for("x.invalid", 443)


async def test_an_allowed_address_comes_back():
    assert await GUARD.address_for("203.0.113.7", 443) == IPv4Address("203.0.113.7")


def test_the_guard_reads_the_relays_own_routes():
    assert isinstance(upstream.UpstreamGuard.from_proc().internal, list)
