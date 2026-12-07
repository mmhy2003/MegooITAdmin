"""The route class for routers whose bodies carry values that must never come back, such as passwords."""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute


class NoInputRoute(APIRoute):
    """pydantic puts the value it refused in each error's input, and FastAPI answers it in the 422: a password too
    long would come back in the response, and in a proxy's log. The errors keep everything else."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def route(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                errors = [{k: v for k, v in error.items() if k != "input"} for error in exc.errors()]
                raise RequestValidationError(errors) from None

        return route
