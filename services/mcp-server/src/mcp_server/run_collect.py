"""Read a dispatched run back until it stops running, or until the ceiling — one loop for every tool.

A review (`review_local_changes`, `review_supplied_diff`) and a knowledge import
(`import_project_knowledge`) both DISPATCH: the call answers with a run, and the answer is read
back. One loop serves them, so "the first read costs no wait" and "no wait outlives the ceiling"
hold for every road at once.

**What it does not do: it never decides that a run failed.** Whatever the last read says is what
comes back, the running state included — that answer means the ceiling was reached with the run
still going, and each tool's renderer says exactly that. Minting a verdict here would put a second
opinion beside the service's own, and the two would disagree on precisely the runs that matter.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

#: The wait before the SECOND read. There is no wait before the first.
POLL_FIRST_SECONDS = 2.0
#: The longest a single wait grows to. A ceiling rather than an unbounded multiply, so a long run
#: is not read once every ten minutes just as it is about to finish.
POLL_LONGEST_SECONDS = 30.0
POLL_GROWTH = 1.5


async def collect_run(
    read: Callable[[], Awaitable[dict[str, Any]]],
    *,
    running: str,
    ceiling_seconds: float,
) -> dict[str, Any]:
    """Call ``read`` until its ``state`` is not ``running``, or until ``ceiling_seconds`` have passed.

    The first read happens with NO wait, so a run that finished while the dispatch was in flight —
    and one that never started — costs a round trip rather than a sleep. Each following wait grows
    by `POLL_GROWTH` up to `POLL_LONGEST_SECONDS`, and every wait is clamped to what is left of the
    ceiling: a poll allowed to sleep past its own deadline is not bounded by it.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + ceiling_seconds
    wait = POLL_FIRST_SECONDS
    while True:
        answer = await read()
        if str(answer.get("state") or "") != running:
            return answer
        remaining = deadline - loop.time()
        if remaining <= 0:
            return answer
        await asyncio.sleep(min(wait, remaining))
        wait = min(wait * POLL_GROWTH, POLL_LONGEST_SECONDS)


__all__ = ["POLL_FIRST_SECONDS", "POLL_GROWTH", "POLL_LONGEST_SECONDS", "collect_run"]
