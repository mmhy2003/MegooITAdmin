"""What counts as a change of a session, and when a session owes a write-up, as SQL conditions. Pure: no I/O."""

from sqlalchemy import ColumnElement, and_, exists, func, or_, select

from app.agents.models import AgentWriteUp, ToolCall
from app.audit.events import RiskClass

CHANGE_CLASSES = (RiskClass.CHANGE.value, RiskClass.DESTRUCTIVE.value)
ENDED_FOR_GOOD = ("done", "nothing_written", "skipped")
MAX_ATTEMPTS = 2


def last_change(session_id: ColumnElement) -> ColumnElement:
    """When the session's last approved change ran, NULL without one. `session_id` is a column of an outer query,
    however deep this is nested in it: by itself SQLAlchemy ties a subquery to the query right around it only, and
    would read the changes of every session."""
    query = select(func.max(ToolCall.finished_at)).where(
        ToolCall.session_id == session_id, ToolCall.state == "run", ToolCall.risk_class.in_(CHANGE_CLASSES)
    )
    return query.correlate_except(ToolCall).scalar_subquery()


def write_up_owed(session_id: ColumnElement) -> ColumnElement[bool]:
    """Something changed since the last write-up that ended for good began. A stopped one, or one that failed once,
    still leaves it owed."""
    covered = exists().where(
        AgentWriteUp.session_id == session_id,
        AgentWriteUp.started_at >= last_change(session_id),
        or_(
            AgentWriteUp.state.in_(ENDED_FOR_GOOD),
            and_(AgentWriteUp.state == "failed", AgentWriteUp.attempt >= MAX_ATTEMPTS),
        ),
    )
    return and_(last_change(session_id).is_not(None), ~covered)
