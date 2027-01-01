"""A small client for Meilisearch: the calls the platform needs, over httpx. Its errors hold a code, never what was
sent and never Meilisearch's message, which can quote a document."""

import asyncio
import time
from typing import Any

import httpx


class MeiliError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class MeiliUnavailable(MeiliError):
    """No answer, a server error, or a task that did not end in time."""


class MeiliForbidden(MeiliError):
    """401 or 403: the key is unknown or lacks the right."""


class MeiliMissing(MeiliError):
    """404."""


class MeiliRefused(MeiliError):
    """Another 4xx."""


class TaskFailed(MeiliError):
    """The task ended as failed or canceled."""


def _code(answer: httpx.Response) -> str:
    try:
        return str(answer.json()["code"])
    except (ValueError, KeyError, TypeError):
        return f"http_{answer.status_code}"


class Meili:
    def __init__(self, url: str, key: str, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 10.0) -> None:
        self._http = httpx.AsyncClient(
            base_url=url, headers={"Authorization": f"Bearer {key}"}, transport=transport, timeout=timeout)

    async def close(self) -> None:
        await self._http.aclose()

    async def _ask(self, method: str, path: str, *, json: Any = None, params: dict | None = None) -> Any:
        try:
            answer = await self._http.request(method, path, json=json, params=params)
        except httpx.HTTPError:
            raise MeiliUnavailable("unreachable") from None
        if answer.status_code in (401, 403):
            raise MeiliForbidden(_code(answer))
        if answer.status_code == 404:
            raise MeiliMissing(_code(answer))
        if answer.status_code >= 500:
            raise MeiliUnavailable(f"http_{answer.status_code}")
        if answer.status_code >= 400:
            raise MeiliRefused(_code(answer))
        return answer.json() if answer.content else None

    # Keys (the master key only)
    async def key(self, uid: str) -> dict | None:
        try:
            return await self._ask("GET", f"/keys/{uid}")
        except MeiliMissing:
            return None

    async def create_key(self, body: dict) -> dict:
        return await self._ask("POST", "/keys", json=body)

    async def delete_key(self, uid: str) -> None:
        await self._ask("DELETE", f"/keys/{uid}")

    # Indexes. A call that returns an int returns its task's uid.
    async def index(self, name: str) -> dict | None:
        try:
            return await self._ask("GET", f"/indexes/{name}")
        except MeiliMissing:
            return None

    async def create_index(self, name: str) -> int:
        return (await self._ask("POST", "/indexes", json={"uid": name, "primaryKey": "id"}))["taskUid"]

    async def delete_index(self, name: str) -> int:
        return (await self._ask("DELETE", f"/indexes/{name}"))["taskUid"]

    async def set_settings(self, name: str, settings: dict) -> int:
        return (await self._ask("PATCH", f"/indexes/{name}/settings", json=settings))["taskUid"]

    async def swap(self, pairs: list[tuple[str, str]]) -> int:
        return (await self._ask("POST", "/swap-indexes", json=[{"indexes": list(p)} for p in pairs]))["taskUid"]

    async def count(self, name: str) -> int:
        return (await self._ask("GET", f"/indexes/{name}/stats"))["numberOfDocuments"]

    # Documents
    async def write(self, name: str, documents: list[dict]) -> int:
        path = f"/indexes/{name}/documents"
        return (await self._ask("POST", path, json=documents, params={"primaryKey": "id"}))["taskUid"]

    async def delete(self, name: str, ids: list[str]) -> int:
        return (await self._ask("POST", f"/indexes/{name}/documents/delete-batch", json=ids))["taskUid"]

    async def delete_where(self, name: str, condition: str) -> int:
        return (await self._ask("POST", f"/indexes/{name}/documents/delete", json={"filter": condition}))["taskUid"]

    async def search(self, name: str, q: str, **options: Any) -> dict:
        return await self._ask("POST", f"/indexes/{name}/search", json={"q": q, **options})

    async def multi_search(self, body: dict) -> dict:
        """One search over several indexes. When one of its queries fails, all of it fails."""
        return await self._ask("POST", "/multi-search", json=body)

    async def wait(self, task_uid: int, timeout: float = 60.0) -> dict:
        """The task once it has succeeded."""
        deadline = time.monotonic() + timeout
        while True:
            task = await self._ask("GET", f"/tasks/{task_uid}")
            if task["status"] == "succeeded":
                return task
            if task["status"] in ("failed", "canceled"):
                raise TaskFailed(str((task.get("error") or {}).get("code") or task["status"]))
            if time.monotonic() > deadline:
                raise MeiliUnavailable("task_timeout")
            await asyncio.sleep(0.05)
