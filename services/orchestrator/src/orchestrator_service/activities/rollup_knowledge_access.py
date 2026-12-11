"""Activity that reconciles the knowledge-access aggregate (AM-2.3.b / AF-15, AF-16).

Orchestration only: telemetry-service owns that database, so the whole reconcile lives
behind its ``RollupKnowledgeAccess`` RPC (database per service). This activity exists
solely to let a Temporal schedule drive it.

Safe to retry, and unusually so: the reconcile RECOMPUTES each day whose raw events
have changed and replaces its rows, rather than adding to counters behind a cursor. A
retried or overlapping run therefore writes the same numbers instead of doubling them,
and it needs no watermark to be right about that (ADR-066).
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

#: Wall-clock allowance for one reconcile pass, declared ONCE and used by both bounds
#: in the path: the workflow's ``start_to_close_timeout`` and the transport deadline
#: derived below. Two numbers here would be two caps that drift, and the shorter one
#: wins silently.
#:
#: 300 s is generous for the steady state, where a pass reconciles the day or two whose
#: fingerprints moved. It is sized for the first run on an install with history, which
#: walks up to ``MAX_DAYS_PER_PASS`` days — and because each day commits on its own, a
#: pass that runs out of time still leaves progress behind for the next one.
RECONCILE_BUDGET_S = 300


@activity.defn
async def rollup_knowledge_access_activity(horizon_days: int = 0) -> int:
    """Invoke telemetry-service.RollupKnowledgeAccess; return days_reconciled.

    Passing 0 takes the server default. Failures bubble — the workflow's retry policy
    handles the transient ones, and the next scheduled fire makes up any run that was
    missed entirely, because nothing here depends on having seen the previous one.
    """
    from ai_council_proto.ai_council.telemetry.v1 import (
        RollupKnowledgeAccessRequest,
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
        resp = await stub.rollup_knowledge_access(
            RollupKnowledgeAccessRequest(horizon_days=horizon_days),
        )
        if resp.days_reconciled:
            logger.info(
                "knowledge_access rollup: %d day(s), %d event(s) → %d entr(ies)",
                resp.days_reconciled, resp.events_read, resp.entries_touched,
            )
        return resp.days_reconciled
    except Exception:
        logger.exception("RollupKnowledgeAccess RPC failed")
        raise
    finally:
        await close_channel_safely(channel)
