"""The one place that asks a decision model, through LiteLLM: one request, no retry.

Only this module imports litellm, so the collector, the logs worker and the executor never load it. Nothing here logs
the command, the key or an exception's text.
"""

import asyncio
import logging
import os
import warnings
from collections.abc import Mapping
from typing import Any

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")  # no download of the price list at import
# LiteLLM's types load lazily, at the first call, and pydantic warns about each of its ReadOnly items.
warnings.filterwarnings("ignore", message=r".*using the `ReadOnly` qualifier", category=UserWarning)
import litellm  # noqa: E402

from app.decision.question import questions, read  # noqa: E402
from app.gateway.classifier.model import Answer, Silent  # noqa: E402

TEST_TIMEOUT_SECONDS = 10.0  # the Owner's Test waits longer than the gateway

litellm.telemetry = False
litellm.suppress_debug_info = True
litellm.turn_off_message_logging = True
for _name in ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy"):
    logging.getLogger(_name).disabled = True
    # A logging config such as uvicorn's enables every existing logger again; it keeps a logger's filters.
    logging.getLogger(_name).addFilter(lambda record: False)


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
