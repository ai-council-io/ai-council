"""Waiting on a one-shot host job whose caller is a person watching a button.

``SuggestBranchName`` and ``CheckClaudeConnection`` both start a short workflow that dispatches one
activity to the host ``agent-job-worker`` and wait for it inline. Both waits tie two clocks on
purpose: the dispatch bounds pickup at ``OUT_OF_BAND_PICKUP_BUDGET`` (60 s,
``workflows/out_of_band.py``) and each op's budget is the SAME 60 s, so a job nobody takes fails at
the very instant the RPC's own timer fires. Both outcomes are "no answer", and only one of them says
WHY — the workflow's sentence names the worker and how to start it, the RPC's names a clock.

So an expired budget is not the answer yet; it is the moment to ask once more, for
:data:`VERDICT_GRACE_S`. A verdict already on its way wins, a run still genuinely working times out
exactly as before, and the caller's own deadline (``deadline_for_budget(budget)``) still sits above
both so this service's message is the one that reaches the screen. One copy for every such wait: two
copies of this rule would drift apart, and the one that drifted would go back to printing a clock.
"""
from __future__ import annotations

import asyncio
from typing import Any, TypeVar

from temporalio.client import WorkflowHandle

T = TypeVar("T")

#: How long a wait lasts PAST its own budget for a verdict the workflow may already hold.
#:
#: NOT a second cap on the operation — the budget is the caller's patience and this does not extend
#: it. It is a collection window for the one verdict minted at the pickup bound.
#:
#: Measured live 2026-09-16 with the host worker stopped: smoke leg 15d read "branch-name generation
#: timed out — try again" — the RPC's own clock — while the workflow's sentence named the worker and
#: how to start it. The cause died one hop from the dialog it was written for.
#:
#: Sized to stay well inside what the caller already allows — MEASURED, not read off the formula,
#: because the formula's floor decides at this size: ``deadline_for_budget(60)`` is 120 s, not 90,
#: since the generic ``DEFAULT_GRPC_TIMEOUT_S`` floor beats budget + 30. The headroom is therefore
#: 60 s and this window spends a twelfth of it, leaving the caller's own timer last to fire.
#:
#: Tests pin the RELATION rather than the number (``TestTheVerdictWindowStaysBetweenItsNeighbours``
#: and its twin for the connection check). The "+ 30" reading this comment once stated was caught by
#: a mutation to 40 s that was expected to breach the bound and did not.
VERDICT_GRACE_S = 5.0


async def await_verdict(handle: WorkflowHandle[Any, T], budget: float) -> T:
    """Wait out ``budget``, then let the workflow speak before the caller's clock does.

    Neither wait cancels anything: cancelling ``handle.result()`` ends the client-side poll, never
    the workflow. Raises ``TimeoutError`` when neither the budget nor the window brought a result.
    """
    try:
        return await asyncio.wait_for(handle.result(), timeout=budget)
    except TimeoutError:
        return await asyncio.wait_for(handle.result(), timeout=VERDICT_GRACE_S)
