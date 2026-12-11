"""Outcome RPC handler: ``StoreSessionOutcome``.

Invoked by the orchestrator's ``EvaluateSessionOutcomesWorkflow`` once
per closed session that had ``edited_files``. Unlike the ingest path,
this is *not* fire-and-forget — the orchestrator retries on failure
and expects durable persistence before marking the workflow complete.
"""
from __future__ import annotations

import logging
import time

import grpclib
from ai_council_proto.ai_council.telemetry.v1 import (
    StoreSessionOutcomeRequest,
    StoreSessionOutcomeResponse,
)

from ai_council_telemetry.grpc_handlers.converters import session_outcome_to_row
from ai_council_telemetry.metrics import (
    db_query_duration_seconds,
    ingest_accepted_events_total,
    ingest_errors_total,
    mark_successful_ingest,
)
from ai_council_telemetry.storage.repository import TelemetryRepository

logger = logging.getLogger(__name__)


class OutcomesHandler:
    """Handles ``StoreSessionOutcome`` — one RPC, one upsert."""

    def __init__(self, repository: TelemetryRepository) -> None:
        self._repository = repository

    async def store_session_outcome(
        self,
        request: StoreSessionOutcomeRequest,
    ) -> StoreSessionOutcomeResponse:
        outcome = request.outcome
        if outcome is None or not outcome.session_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "outcome.session_id is required",
            )

        try:
            row = session_outcome_to_row(outcome, request.write_fields)
        except ValueError as exc:
            # A misspelled field name would otherwise drop the column the request existed
            # to write, and answer OK while doing so.
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                str(exc),
            ) from exc

        start = time.perf_counter()
        try:
            await self._repository.upsert_session_outcome(row)
        except Exception:  # noqa: BLE001
            ingest_errors_total.labels(operation="upsert_session_outcome").inc()
            logger.exception(
                "Failed to upsert session outcome: session_id=%s",
                outcome.session_id,
            )
            raise
        finally:
            db_query_duration_seconds.labels(
                operation="upsert_session_outcome",
            ).observe(time.perf_counter() - start)

        mark_successful_ingest()
        ingest_accepted_events_total.labels(kind="session_outcome").inc()
        return StoreSessionOutcomeResponse()
