"""Activity that reconciles the search-quality aggregate (AM-4.1 / AF-5).

Orchestration only: telemetry-service owns that database, so the whole reconcile lives
behind its ``RollupSearchFollowups`` RPC (database per service). This activity exists
solely to let a Temporal schedule drive it.

Safe to retry, and unusually so: the reconcile RECOMPUTES each day and replaces its
rows, rather than adding to counters. A retried or overlapping run therefore writes the
same numbers instead of doubling them, and it needs no watermark to be right about that.
"""

from __future__ import annotations

import logging

from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: Wall-clock allowance for one reconcile pass, declared ONCE and used by both bounds in
#: the path: the workflow's ``start_to_close_timeout`` and the transport deadline derived
#: below. Two numbers here would be two caps that drift, and the shorter one wins
#: silently — incident b2d6b03a, where a 120 s transport default killed a call the server
#: was allowed 3600 s for and reported it as a transport error.
#:
#: 300 s is generous: reconciling 76 days of the live corpus takes 0.6 s. It is sized for
#: the first run on an install with years of history, which walks every day once.
RECONCILE_BUDGET_S = 300


@activity.defn
async def rollup_search_followups_activity(horizon_days: int = 0) -> int:
    """Invoke telemetry-service.RollupSearchFollowups; return days_reconciled.

    Passing 0 takes the server default. Failures bubble — the workflow's retry policy
    handles the transient ones, and the next scheduled fire makes up any run that was
    missed entirely, because nothing here depends on having seen the previous one.
    """
    from ai_council_proto.ai_council.telemetry.v1 import (
        RollupSearchFollowupsRequest,
        TelemetryServiceStub,
    )

    # Derived from the activity's own budget, so Temporal's start_to_close is the bound
    # that fires first and the failure names the operation rather than the transport.
    stub, channel = create_stub(
        TelemetryServiceStub,
        settings.telemetry_service_host,
        timeout=deadline_for_budget(RECONCILE_BUDGET_S),
    )
    try:
        resp = await stub.rollup_search_followups(
            RollupSearchFollowupsRequest(horizon_days=horizon_days),
        )
        if resp.days_reconciled:
            logger.info(
                "search-followup rollup: %d day(s) → %d pair(s) over %d eligible "
                "search(es); %d empty, %d unmeasurable",
                resp.days_reconciled, resp.pairs, resp.eligible,
                resp.empty, resp.unmeasurable,
            )
        return resp.days_reconciled
    except Exception:
        logger.exception("RollupSearchFollowups RPC failed")
        raise
    finally:
        await close_channel_safely(channel)
