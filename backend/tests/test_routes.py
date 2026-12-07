from typing import Annotated

from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, StringConstraints

from app.core.routes import NoInputRoute


class _Body(BaseModel):
    word: Annotated[str, StringConstraints(max_length=3)]


async def test_a_422_keeps_the_errors_and_drops_the_input():
    router = APIRouter(route_class=NoInputRoute)

    @router.post("/words")
    async def post_word(body: _Body) -> None:
        pass

    app = FastAPI()
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/words", json={"word": "canary-value"})

    assert response.status_code == 422
    assert "canary-value" not in response.text
    error = response.json()["detail"][0]
    assert error["loc"] == ["body", "word"]
    assert error["type"] == "string_too_long"
