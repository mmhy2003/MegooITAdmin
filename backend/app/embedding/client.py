"""The one place that asks the embedding model, through LiteLLM: one request, no retry. Nothing here logs a text, the
key or an exception's text."""

import asyncio
import math
from collections.abc import Sequence
from typing import Any

from app.core.litellm_quiet import litellm, never_connected

TEST_TIMEOUT_SECONDS = 10.0
MAX_DIMENSIONS = 16_000  # the most a vector column stores


class EmbeddingFailed(Exception):
    """The model gave no usable answer: too_slow, key_refused, unknown_model, refused, rate_limited, unreachable,
    provider_error, out_of_shape, vault_unavailable or error."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def embed(
    model: str, api_base: str | None, key: str | None, texts: Sequence[str], timeout: float
) -> list[list[float]]:
    """One list of numbers per text, in the texts' order, all of one length, or EmbeddingFailed(reason)."""
    try:
        response = await asyncio.wait_for(
            litellm.aembedding(
                model=model,
                input=list(texts),
                api_key=key or None,
                api_base=api_base or None,
                timeout=timeout,
                num_retries=0,
                max_retries=0,
                encoding_format="float",
                drop_params=True,
            ),
            timeout,
        )
    except (TimeoutError, litellm.Timeout):
        raise EmbeddingFailed("too_slow") from None
    except (litellm.AuthenticationError, litellm.PermissionDeniedError):
        raise EmbeddingFailed("key_refused") from None
    except litellm.NotFoundError:
        raise EmbeddingFailed("unknown_model") from None
    except (litellm.BadRequestError, litellm.UnprocessableEntityError):
        raise EmbeddingFailed("refused") from None
    except litellm.RateLimitError:
        raise EmbeddingFailed("rate_limited") from None
    except litellm.APIConnectionError:
        raise EmbeddingFailed("unreachable") from None
    except (litellm.InternalServerError, litellm.ServiceUnavailableError, litellm.APIError) as e:
        raise EmbeddingFailed("unreachable" if never_connected(e) else "provider_error") from None
    except Exception:
        raise EmbeddingFailed("error") from None
    return _read(response, len(texts))


def _read(response: Any, count: int) -> list[list[float]]:
    try:
        data = response.model_dump()["data"]
        vectors = [[float(n) for n in item["embedding"]] for item in sorted(data, key=lambda item: item["index"])]
    except (AttributeError, KeyError, TypeError, ValueError):
        raise EmbeddingFailed("out_of_shape") from None
    lengths = {len(vector) for vector in vectors}
    fits = len(vectors) == count and len(lengths) == 1 and 0 < min(lengths) <= MAX_DIMENSIONS
    if not fits or not all(any(vector) and all(map(math.isfinite, vector)) for vector in vectors):
        raise EmbeddingFailed("out_of_shape")
    return vectors
