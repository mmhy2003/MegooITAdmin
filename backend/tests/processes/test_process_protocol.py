import json
import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.processes.protocol import (
    ON_FEED,
    REQUEST,
    REQUESTS,
    TO_VIEWER,
    Changes,
    Details,
    DetailsFailed,
    DetailsRequest,
    Ended,
    Refused,
    Table,
    WatchRequest,
    encode,
    feed_channel,
    viewer_channel,
)

HEX = "0123456789abcdef0123456789abcdef"
NOW = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
ROW = {"pid": 1, "start": 5, "name": "sshd", "protected": "pid_1"}


def test_the_channel_names():
    server_id = uuid.uuid4()

    assert REQUESTS == "processes:requests"
    assert viewer_channel(HEX) == f"processes:viewer:{HEX}"
    assert feed_channel(server_id) == f"processes:feed:{server_id}"


def test_the_requests_go_round_trip():
    server_id = uuid.uuid4()
    for request in (
        WatchRequest(type="watch", socket_id=HEX, request_id=HEX, server_id=server_id),
        DetailsRequest(type="details", socket_id=HEX, request_id=HEX, server_id=server_id, pid=42, start=1234),
    ):
        assert REQUEST.validate_json(encode(request)) == request


def test_the_messages_to_a_viewer_go_round_trip():
    for message in (
        Table(type="table", request_id=HEX, run_id=HEX, time=NOW, ctl=2, hidden=False, truncated=False,
              memory_total=1 << 30, processes=[ROW]),
        Table(type="table", request_id=HEX, run_id=HEX, time=NOW, ctl=None, hidden=True, truncated=True,
              memory_total=0, processes=[]),
        Refused(type="refused", request_id=HEX, reason="host_key_not_pinned"),
        Details(type="details", request_id=HEX, pid=1, start=5, ports=[{"address": "0.0.0.0", "port": 22}], files=7,
                read_at=NOW),
        Details(type="details", request_id=HEX, pid=1, start=5, ports=None, files=None, read_at=NOW),
        DetailsFailed(type="details_failed", request_id=HEX, pid=1, start=5, reason="process_gone"),
    ):
        assert TO_VIEWER.validate_json(encode(message)) == message


def test_the_messages_on_a_feed_go_round_trip():
    for message in (
        Changes(type="changes", time=NOW, changed=[ROW], gone=[{"pid": 2, "start": 9}], truncated=False),
        Ended(type="ended", reason="not_available"),
    ):
        assert ON_FEED.validate_json(encode(message)) == message


@pytest.mark.parametrize(
    "adapter, message",
    [
        (REQUEST, {"type": "kill", "socket_id": HEX, "request_id": HEX, "server_id": str(uuid.uuid4())}),
        (TO_VIEWER, {"type": "opened", "request_id": HEX, "reason": "x"}),
        (ON_FEED, {"type": "lines", "lines": []}),
    ],
)
def test_an_unknown_type_is_refused(adapter, message):
    with pytest.raises(ValidationError):
        adapter.validate_json(json.dumps(message))


@pytest.mark.parametrize(
    "change", [{"socket_id": "abc"}, {"request_id": HEX.upper()}, {"server_id": "nope"}, {"pid": 0}, {"start": -1}]
)
def test_a_bad_details_request_is_refused(change):
    message = {"type": "details", "socket_id": HEX, "request_id": HEX, "server_id": str(uuid.uuid4()), "pid": 1,
               "start": 0} | change

    with pytest.raises(ValidationError):
        REQUEST.validate_json(json.dumps(message))
