import json
import uuid

import pytest
from pydantic import ValidationError

from app.logs.listing import ListedUnit
from app.logs.protocol import (
    LISTING,
    ON_SOURCE,
    REQUEST,
    REQUESTS,
    TO_VIEWER,
    WORKER,
    Alive,
    Ended,
    Lines,
    ListFailed,
    Listed,
    ListRequest,
    Opened,
    OpenRequest,
    Refused,
    Skipped,
    encode,
    listing_channel,
    source_channel,
    viewer_channel,
)
from app.logs.sources import JournalSource

HEX = "0123456789abcdef0123456789abcdef"
LINE = {"seq": 1, "time": "2026-11-27T12:00:00Z", "text": "hello"}


def test_the_channel_names():
    assert REQUESTS == "logs:requests"
    assert WORKER == "logs:worker"
    assert viewer_channel(HEX) == f"logs:viewer:{HEX}"
    assert source_channel(HEX) == f"logs:source:{HEX}"


def test_an_open_request_goes_round_trip():
    source = JournalSource(kind="journal", server_id=uuid.uuid4(), unit="ssh.service")
    request = OpenRequest(type="open", socket_id=HEX, request_id=HEX, source=source)

    assert OpenRequest.model_validate_json(encode(request)) == request


def test_the_messages_to_a_viewer_go_round_trip():
    for message in (
        Opened(type="opened", request_id=HEX, key=HEX, run_id=HEX, lines=[LINE], last_seq=1),
        Refused(type="refused", request_id=HEX, key=HEX, reason="not_allowed"),
    ):
        assert TO_VIEWER.validate_json(encode(message)) == message


def test_the_messages_on_a_source_go_round_trip():
    for message in (
        Lines(type="lines", lines=[LINE]),
        Skipped(type="skipped", count=3, after_seq=1),
        Ended(type="ended", reason="exited", status=1),
        Ended(type="ended", reason="idle"),
    ):
        assert ON_SOURCE.validate_json(encode(message)) == message


def test_alive_goes_round_trip():
    alive = Alive(type="alive", run_id=HEX)

    assert Alive.model_validate_json(encode(alive)) == alive


def test_an_open_request_refuses_a_socket_id_that_is_not_32_hex():
    source = JournalSource(kind="journal", server_id=uuid.uuid4())
    for socket_id in ("abc", HEX.upper(), HEX + "0", HEX[:-1] + "g"):
        with pytest.raises(ValidationError):
            OpenRequest(type="open", socket_id=socket_id, request_id=HEX, source=source)


def test_on_source_refuses_an_unknown_type():
    with pytest.raises(ValidationError):
        ON_SOURCE.validate_json('{"type": "opened", "lines": []}')


def test_listing_channel():
    assert listing_channel("a" * 32) == "logs:listing:" + "a" * 32


def test_a_list_request_round_trips():
    request = ListRequest(type="list", request_id=HEX, server_id=uuid.uuid4(), what="files")
    source = JournalSource(kind="journal", server_id=uuid.uuid4(), unit="ssh.service")
    open_request = OpenRequest(type="open", socket_id=HEX, request_id=HEX, source=source)

    assert REQUEST.validate_json(encode(request)) == request
    assert REQUEST.validate_json(encode(open_request)) == open_request


@pytest.mark.parametrize(
    "change",
    [{"request_id": "xyz"}, {"what": "timers"}, {"server_id": "nope"}, {"type": "listing"}],
)
def test_a_bad_list_request_is_refused(change):
    message = {"type": "list", "request_id": HEX, "server_id": str(uuid.uuid4()), "what": "units"} | change

    with pytest.raises(ValidationError):
        REQUEST.validate_json(json.dumps(message))


def test_listed_and_list_failed_round_trip():
    unit = ListedUnit(unit="ssh.service", description="OpenBSD Secure Shell server", state="running")
    for message in (
        Listed(type="listed", request_id=HEX, what="units", units=[unit], truncated=True),
        Listed(type="listed", request_id=HEX, what="files", files=["/var/log/syslog"]),
        ListFailed(type="list_failed", request_id=HEX, reason="timeout"),
    ):
        assert LISTING.validate_json(encode(message)) == message

    bogus = {"type": "listed", "request_id": HEX, "what": "units",
             "units": [{"unit": "ssh.service", "description": "", "state": "bogus"}]}
    with pytest.raises(ValidationError):
        LISTING.validate_json(json.dumps(bogus))
