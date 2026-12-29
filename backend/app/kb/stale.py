"""The stale rule of the knowledge base: a verified entry is checked again some time after its last verification. One
rule, for an entry and for a query."""

from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, and_

from app.kb.models import KbEntry

STALE_AFTER = timedelta(days=180)


def is_stale(entry: KbEntry, now: datetime) -> bool:
    """A verified entry whose last verification is more than STALE_AFTER old. The same rule as stale()."""
    return entry.state == "verified" and entry.last_verified_at < now - STALE_AFTER


def stale(now: datetime) -> ColumnElement[bool]:
    return and_(KbEntry.state == "verified", KbEntry.last_verified_at < now - STALE_AFTER)


def fresh(now: datetime) -> ColumnElement[bool]:
    """A verified entry that is not stale."""
    return and_(KbEntry.state == "verified", KbEntry.last_verified_at >= now - STALE_AFTER)
