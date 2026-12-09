"""python -m app.gateway.decision_check asks the model once from the gateway's container.

It reads the Owner's settings and opens the model key as the gateway does, asks about the sample command with the
Owner's Test timeout, and prints one line: the answer, why the model was silent, or that it is off. It exits with 0
only when the model answered. Nothing it prints holds the key.
"""

import asyncio
import logging
import sys
import time

from app.core.db import SessionLocal
from app.decision.client import TEST_TIMEOUT_SECONDS
from app.decision.question import SAMPLE_COMMAND
from app.gateway.classifier.model import Silent
from app.gateway.decision import DecisionModels


async def check(models: DecisionModels) -> tuple[int, str]:
    """The exit status and the line to print."""
    model = await models.model_now(timeout=TEST_TIMEOUT_SECONDS)
    if model is None:
        return 1, "off: the decision model is switched off or not set up"
    started = time.monotonic()
    try:
        answer = await model.classify(SAMPLE_COMMAND)
    except Silent as silent:
        return 1, f"silent {silent.reason} {round((time.monotonic() - started) * 1000)} ms"
    ms = round((time.monotonic() - started) * 1000)
    p = answer.probabilities
    return 0, (
        f"ok {ms} ms model={answer.model} server_read={p['server_read']:.2f} change={p['change']:.2f}"
        f" destructive={p['destructive']:.2f} steering={answer.steering:.2f}"
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    status, line = asyncio.run(check(DecisionModels(SessionLocal)))
    print(line)
    sys.exit(status)


if __name__ == "__main__":
    main()
