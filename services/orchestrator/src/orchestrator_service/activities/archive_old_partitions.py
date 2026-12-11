"""Activity that runs telemetry retention (AF-95).

Orchestration only: telemetry-service owns that database, so the DROP and the journal
row live behind its ``ArchiveOldPartitions`` RPC (database per service). This activity
exists solely to let a Temporal schedule drive it.

Safe to retry. A partition already dropped is simply absent on the next pass, and the
journal row is written with ``ON CONFLICT DO NOTHING`` — so a retried run archives
whatever is still left and claims nothing about what it did not do.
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

#: Wall-clock allowance for one retention pass, declared ONCE and used by both bounds
#: in the path: the workflow's ``start_to_close_timeout`` and the transport deadline
#: derived below. Two numbers here would be two caps that drift, and the shorter one
#: wins silently.
#:
#: 300 s because the expensive part is not the DROP — that is a catalogue operation —
#: but the ``COUNT(*)`` taken before it, on a partition that may hold a year of a busy
#: install's events. Sized for the first pass on a system that has never had retention
#: at all, which is every existing install: migration 001 announced this workflow and
#: it was never written.
ARCHIVE_PARTITIONS_BUDGET_S = 300


@activity.defn
async def archive_old_partitions_activity(retention_months: int = 0) -> int:
    """Invoke telemetry-service.ArchiveOldPartitions; return partitions archived.

    Passing 0 takes the server's configured window. The server also REFUSES to apply
    a window shorter than its reconcile horizon, so a misconfiguration here cannot
    take days the aggregates may still recompute.
    """
    from ai_council_proto.ai_council.telemetry.v1 import (
        ArchiveOldPartitionsRequest,
        TelemetryServiceStub,
    )

    stub, channel = create_stub(
        TelemetryServiceStub,
        settings.telemetry_service_host,
        timeout=deadline_for_budget(ARCHIVE_PARTITIONS_BUDGET_S),
    )
    try:
        resp = await stub.archive_old_partitions(
            ArchiveOldPartitionsRequest(retention_months=retention_months),
        )
        if resp.partitions_archived:
            logger.info(
                "telemetry retention: %d partition(s), %d row(s), keeping %d month(s)",
                resp.partitions_archived, resp.rows_dropped, resp.retention_months,
            )
        if resp.partitions_refused:
            # Its own line, at WARNING, because it is the case a reader of the line
            # above cannot infer: a pass that archived nothing because everything due
            # was refused looks exactly like a pass with nothing to do (AF-193). The
            # server log names each partition and its SQLSTATE; this says how many.
            logger.warning(
                "telemetry retention left %d partition(s) alone — the server log "
                "names each one and why; most often a partition owned by another "
                "role, which needs ownership granted before retention can reach it",
                resp.partitions_refused,
            )
        # Deliberately NOT carried into the activity's return value or
        # `ArchiveOldPartitionsOutput`: the reader who acts on a refusal is an
        # operator granting ownership, and this WARNING is what reaches them. Widening
        # the activity result from `int` to a dataclass would change what in-flight
        # histories must decode, which fails as an endless workflow-task retry rather
        # than an error — a real cost paid for a value nothing downstream branches on.
        return resp.partitions_archived
    except Exception:
        logger.exception("ArchiveOldPartitions RPC failed")
        raise
    finally:
        await close_channel_safely(channel)
