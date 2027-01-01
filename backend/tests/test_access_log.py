"""The access log holds the full address of every request, and never what a person searched for."""

import logging
import logging.config
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import uvicorn
from auth_helpers import signed_in
from httpx import AsyncClient
from socket_helpers import serving

from app.auth.sessions import COOKIE
from app.core.access_log import HideSearchText, hide_search_text
from app.main import create_app

WORD = "zebrafinch"


@pytest.mark.parametrize(
    ("address", "logged"),
    [
        ("/api/search?q=disk&page=2", "/api/search?q=[hidden]&page=2"),
        ("/api/search?type=server&q=disk%20full&page=2", "/api/search?type=server&q=[hidden]&page=2"),
        ("/api/search?q=disk&q=web", "/api/search?q=[hidden]&q=[hidden]"),
        ("/api/search?q=", "/api/search?q=[hidden]"),
        ("/api/search?q=a=b?c", "/api/search?q=[hidden]"),
        ("/api/search?%71=disk", "/api/search?%71=[hidden]"),
    ],
)
def test_the_search_text_is_hidden(address, logged):
    assert hide_search_text(address) == logged


@pytest.mark.parametrize("address", ["/api/x?query=disk&tag=q", "/api/health", "/api/search?q"])
def test_an_address_without_a_search_text_stays_as_it_is(address):
    assert hide_search_text(address) == address


@contextmanager
def access_lines() -> Iterator[list[str]]:
    """The lines of Uvicorn's access log while the block runs. caplog misses them: this logger does not propagate."""
    lines: list[str] = []

    class Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage())

    handler = Keep()
    log = logging.getLogger("uvicorn.access")
    log.addHandler(handler)
    try:
        yield lines
    finally:
        log.removeHandler(handler)


async def test_no_line_of_the_access_log_holds_what_a_person_searched_for(api, clock):
    paths = ["/api/search", "/api/audit/events", "/api/kb/entries"]
    async with (
        signed_in(api, clock, "olive@example.com", platform_role="owner") as (_, browser),
        serving(create_app(), log_level="info") as base,
        AsyncClient(base_url=f"http://{base}", cookies={COOKIE: browser.cookies[COOKIE]}) as client,
    ):
        with access_lines() as lines:
            for path in paths:
                # Any status will do: this environment may have no search index.
                await client.get(path, params={"q": WORD})
            await client.get("/api/health", params={"page": 2})
    assert len(lines) == len(paths) + 1
    for path, line in zip(paths, lines, strict=False):
        assert f"{path}?q=[hidden] " in line
    assert not [line for line in lines if WORD in line]
    # Uvicorn writes the full address, so the lines above would hold the word without the filter.
    assert "/api/health?page=2 " in lines[-1]


def test_the_filter_is_there_once_and_outlives_a_logging_config():
    create_app()
    create_app()
    logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
    filters = logging.getLogger("uvicorn.access").filters
    assert len([one for one in filters if isinstance(one, HideSearchText)]) == 1
