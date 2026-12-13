"""The agents' one model call, through LiteLLM: a chat completion with the gateway's tools, read into the answer's text,
its tool calls, its usage and its cost. With `on_text` the call streams, and each piece of the text is passed on as it
comes. Nothing here logs the messages, the key or an exception's text."""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.litellm_quiet import litellm

REASONS = ("too_slow", "key_refused", "unknown_model", "unreachable", "provider_error", "context_too_long", "error")
RETRIES = 2


@dataclass(frozen=True)
class ToolCallAsked:
    id: str
    name: str
    arguments: dict[str, Any] | None  # None when the model's arguments are not a JSON object


@dataclass(frozen=True)
class ModelAnswer:
    text: str | None
    tool_calls: tuple[ToolCallAsked, ...]
    input_tokens: int
    output_tokens: int
    cost_microusd: int | None  # None when LiteLLM has no price for the model


class ModelFailed(Exception):
    """The model gave no answer, for `reason`, one of REASONS."""

    def __init__(self, reason: str) -> None:
        if reason not in REASONS:
            raise ValueError(f"unknown reason {reason!r}")
        super().__init__(reason)
        self.reason = reason


async def complete(
    model: str,
    api_base: str | None,
    key: str | None,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    timeout: float,
    *,
    retries: int = RETRIES,
    tool_choice: str | None = None,
    on_text: Callable[[str], None] | None = None,
) -> ModelAnswer:
    """The model's answer to `messages`, or ModelFailed(reason). LiteLLM retries a failed request `retries` times; a
    stream that fails after its first piece fails the call."""
    request = {
        "model": model,
        "messages": messages,
        "tools": tools or None,
        "tool_choice": tool_choice,
        "api_key": key or None,
        "api_base": api_base or None,
        "timeout": timeout,
        "num_retries": retries,
    }
    call = litellm.acompletion(**request) if on_text is None else _streamed(request, on_text)
    try:
        response = await asyncio.wait_for(call, timeout * (retries + 1))
    except ModelFailed:
        raise
    except (TimeoutError, litellm.Timeout):
        raise ModelFailed("too_slow") from None
    except litellm.ContextWindowExceededError:  # a BadRequestError: before it
        raise ModelFailed("context_too_long") from None
    except (litellm.AuthenticationError, litellm.PermissionDeniedError):
        raise ModelFailed("key_refused") from None
    except (litellm.NotFoundError, litellm.BadRequestError):
        raise ModelFailed("unknown_model") from None
    except litellm.APIConnectionError:
        raise ModelFailed("unreachable") from None
    except (litellm.RateLimitError, litellm.InternalServerError, litellm.ServiceUnavailableError, litellm.APIError) as e:
        # LiteLLM reports a refused connection to an OpenAI-compatible provider as an InternalServerError.
        raise ModelFailed("unreachable" if _never_connected(e) else "provider_error") from None
    except Exception:
        raise ModelFailed("error") from None
    message = response.choices[0].message
    usage = getattr(response, "usage", None)
    return ModelAnswer(
        text=message.content or None,
        tool_calls=tuple(_asked(call) for call in message.tool_calls or ()),
        input_tokens=getattr(usage, "prompt_tokens", None) or 0,
        output_tokens=getattr(usage, "completion_tokens", None) or 0,
        cost_microusd=_cost(response, model),
    )


async def _streamed(request: dict[str, Any], on_text: Callable[[str], None]) -> Any:
    """The streamed completion of `request`, rebuilt whole, after each piece of its text went to `on_text`."""
    stream = await litellm.acompletion(**request, stream=True, stream_options={"include_usage": True})
    chunks = []
    async for chunk in stream:
        chunks.append(chunk)
        choices = getattr(chunk, "choices", None) or []
        text = getattr(choices[0].delta, "content", None) if choices else None
        if text:
            on_text(text)
    response = litellm.stream_chunk_builder(chunks, messages=request["messages"])
    if response is None:  # a stream without a chunk
        raise ModelFailed("provider_error")
    return response


def _never_connected(error: BaseException) -> bool:
    """Whether `error` was caused by a connection that never opened."""
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, httpx.ConnectError | ConnectionError):
            return True
        cause = cause.__cause__ or cause.__context__
    return False


def _asked(call: Any) -> ToolCallAsked:
    try:
        arguments = json.loads(call.function.arguments or "")
    except (TypeError, ValueError):
        arguments = None
    return ToolCallAsked(call.id, call.function.name, arguments if isinstance(arguments, dict) else None)


def _cost(response: Any, model: str) -> int | None:
    """The call's cost in millionths of a dollar, or None when LiteLLM has no price for the model."""
    try:
        cost = litellm.completion_cost(completion_response=response, model=model)
    except Exception:
        return None
    if isinstance(cost, bool) or not isinstance(cost, int | float) or not cost > 0:
        return None
    return round(cost * 1_000_000)
