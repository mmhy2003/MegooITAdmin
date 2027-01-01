"""Hides what a person searched for in Uvicorn's access log, which holds the full address of every request. Every page
sends its search text as `q`."""

import logging
from urllib.parse import unquote_plus

HIDDEN = "[hidden]"


def _hidden(part: str) -> str:
    name, equals, _ = part.partition("=")
    return f"{name}={HIDDEN}" if equals and unquote_plus(name) == "q" else part


def hide_search_text(address: str) -> str:
    path, mark, query = address.partition("?")
    return path + mark + "&".join(_hidden(part) for part in query.split("&"))


class HideSearchText(logging.Filter):
    """Rewrites the record's arguments: the address is one of them."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(hide_search_text(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True


def hide_search_text_in_access_log() -> None:
    """Once per process. A logging config set later keeps a logger's filters."""
    log = logging.getLogger("uvicorn.access")
    if not any(isinstance(one, HideSearchText) for one in log.filters):
        log.addFilter(HideSearchText())
