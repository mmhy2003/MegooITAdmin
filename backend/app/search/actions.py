"""The audit event of a rebuilt search index. It holds counts and codes, never a document's text."""

from app.audit import Actor, Event, Result

SEARCH_REINDEXED = "search.reindexed"
INDEXER = Actor.system("indexer")


def reindexed(reason: str, asked_by: str, counts: dict[str, int], error: str | None = None) -> Event:
    detail = {"cause": reason, "asked_by": asked_by, "documents": counts}
    if error is not None:
        detail["error"] = error
    result = Result.SUCCESS if error is None else Result.FAILURE
    return Event(action=SEARCH_REINDEXED, actor=INDEXER, result=result, result_detail=detail)
