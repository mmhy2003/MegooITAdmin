"""The one module that imports litellm, quietly: no download of the price list, no telemetry, and none of its loggers
writes a record. Every model client takes `litellm` from here, so the collector, the logs worker and the executor never
load it."""

import logging
import os
import warnings

import httpx

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")  # no download of the price list at import
# LiteLLM's types load lazily, at the first call, and pydantic warns about each of its ReadOnly items.
warnings.filterwarnings("ignore", message=r".*using the `ReadOnly` qualifier", category=UserWarning)
# Rebuilding a streamed answer reads pydantic's model fields on an instance, which pydantic 2.11 deprecates.
warnings.filterwarnings("ignore", message=r"Accessing the 'model_(computed_)?fields' attribute on the instance")
import litellm  # noqa: E402

litellm.telemetry = False
litellm.suppress_debug_info = True
litellm.turn_off_message_logging = True
# LiteLLM's embedding() reads max_retries=0 as "not set" and takes this default, 2, so a failed request would be sent
# three times. Only its OpenAI and Azure embeddings read it here: a completion's retries come from num_retries.
litellm.DEFAULT_MAX_RETRIES = 0
for _name in ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy"):
    logging.getLogger(_name).disabled = True
    # A logging config such as uvicorn's enables every existing logger again; it keeps a logger's filters.
    logging.getLogger(_name).addFilter(lambda record: False)

__all__ = ["litellm", "never_connected"]


def never_connected(error: BaseException) -> bool:
    """Whether `error` was caused by a connection that never opened."""
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, httpx.ConnectError | ConnectionError):
            return True
        cause = cause.__cause__ or cause.__context__
    return False
