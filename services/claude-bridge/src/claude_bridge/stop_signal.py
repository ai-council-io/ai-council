"""SIGTERM — the stop systemd and docker send — ends the bridge the way Ctrl-C does."""
from __future__ import annotations

import asyncio
import signal
from collections.abc import Coroutine
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


async def run_until_sigterm(main: Coroutine[Any, Any, None]) -> None:
    """Run ``main``; on SIGTERM cancel it, let its ``finally`` blocks run, and return normally.

    This is what ``asyncio.run`` already does for SIGINT. A process that dies by SIGTERM skips
    the bridge's shutdown (a running turn gets no terminal row) and makes ``uv run`` report a
    failure, which leaves a stopped unit ``failed``. The handler is in place before ``main``
    starts, so a stop sent while the bridge boots cancels the boot.
    """
    task = asyncio.ensure_future(main)
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise  # this coroutine itself was cancelled (SIGINT): not a SIGTERM stop to absorb
        logger.info("SIGTERM received — the bridge has shut down")
