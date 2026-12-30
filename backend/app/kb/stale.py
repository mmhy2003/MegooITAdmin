"""When the knowledge base's entries are old. The stale rule: a verified entry is checked again some time after its last
verification; one rule, for an entry and for a query. And a server's facts, which are out of date much sooner."""

from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, and_

from app.kb.models import KbEntry

STALE_AFTER = timedelta(days=180)
FACTS_OUT_OF_DATE_AFTER = timedelta(days=3)


def is_stale(entry: KbEntry, now: datetime) -> bool:
    """A verified entry whose last verification is more than STALE_AFTER old. The same rule as stale()."""
    return entry.state == "verified" and entry.last_verified_at < now - STALE_AFTER


def stale(now: datetime) -> ColumnElement[bool]:
    return and_(KbEntry.state == "verified", KbEntry.last_verified_at < now - STALE_AFTER)


def fresh(now: datetime) -> ColumnElement[bool]:
    """A verified entry that is not stale."""
    return and_(KbEntry.state == "verified", KbEntry.last_verified_at >= now - STALE_AFTER)


def facts_out_of_date(at: datetime, now: datetime) -> bool:
    """`at` is when the server last told its facts."""
    return at < now - FACTS_OUT_OF_DATE_AFTER
