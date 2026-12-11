"""The one place that asks a decision model, through LiteLLM: one request, no retry.

It takes litellm from app.core.litellm_quiet, so the collector, the logs worker and the executor never load it. Nothing
here logs the command, the key or an exception's text.
"""

import asyncio
from collections.abc import Mapping
from typing import Any

from app.core.litellm_quiet import litellm
from app.decision.question import questions, read
from app.gateway.classifier.model import Answer, Silent

TEST_TIMEOUT_SECONDS = 10.0  # the Owner's Test waits longer than the gateway


async def ask(model: str, api_base: str | None, key: str | None, command: str, timeout: float) -> Answer:
    """The model's answer about `command`, or Silent(reason)."""
    try:
        response = await asyncio.wait_for(
            litellm.asystemone(
                model=model,
                state=command,
                questions=questions(),
                api_key=key or None,
                api_base=api_base or None,
                timeout=timeout,
                num_retries=0,
            ),
            timeout,
        )
    except (TimeoutError, litellm.Timeout):
        raise Silent("too_slow") from None
    except (litellm.AuthenticationError, litellm.PermissionDeniedError):
        raise Silent("key_refused") from None
    except (litellm.NotFoundError, litellm.BadRequestError):
        raise Silent("unknown_model") from None  # a 404, or a name whose provider LiteLLM does not know
    except litellm.APIConnectionError:
        raise Silent("unreachable") from None
    except (litellm.RateLimitError, litellm.InternalServerError, litellm.ServiceUnavailableError, litellm.APIError):
        raise Silent("provider_error") from None
    except Exception:
        raise Silent("error") from None
    return read(_plain(response))


def _plain(response: object) -> Mapping[str, Any]:
    """The response as plain dicts."""
    if hasattr(response, "model_dump"):
        return response.model_dump()
    if isinstance(response, Mapping):
        return dict(response)
    raise Silent("out_of_shape")
