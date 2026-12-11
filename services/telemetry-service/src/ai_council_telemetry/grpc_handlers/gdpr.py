"""GDPR handler: ``DeleteUserTelemetry``.

Cascades the delete across all four tables in a single transaction
and writes an audit entry into ``client_hook_event`` for the operator.
Per roadmap §2.1.2, this RPC is only exposed through api-gateway for
the user deleting their own data, or for an admin role. The gateway
enforces that — this handler trusts the caller once the request arrives.
"""
from __future__ import annotations

import logging
import time

import grpclib
from ai_council_proto.ai_council.telemetry.v1 import (
    DeleteUserTelemetryRequest,
    DeleteUserTelemetryResponse,
)

from ai_council_telemetry.grpc_handlers.converters import normalise_uuid
from ai_council_telemetry.metrics import (
    db_query_duration_seconds,
    ingest_errors_total,
)
from ai_council_telemetry.storage.repository import TelemetryRepository

logger = logging.getLogger(__name__)


class GdprHandler:
    """Handles ``DeleteUserTelemetry``."""

    def __init__(self, repository: TelemetryRepository) -> None:
        self._repository = repository

    async def delete_user_telemetry(
        self,
        request: DeleteUserTelemetryRequest,
    ) -> DeleteUserTelemetryResponse:
        """Erase one user's telemetry across every table, and audit the erasure.

        COVERAGE: n/a — this handler deletes rather than counts, and the numbers it
        returns are rows it actually removed. An event that never arrived is not a
        row, so there is nothing for a lost event to distort: the count cannot be
        too high, and "too low" is not a defect of this answer but of the ingest the
        gap ledger already records elsewhere (AF-191).
        """
        user_id = normalise_uuid(request.user_id)
        if user_id is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "valid user_id is required",
            )
        requester = normalise_uuid(request.requested_by_user_id) or "system"

        start = time.perf_counter()
        try:
            stats = await self._repository.delete_user_telemetry(
                user_id=user_id,
                requested_by_user_id=requester,
            )
        except Exception:  # noqa: BLE001
            ingest_errors_total.labels(operation="delete_user_telemetry").inc()
            logger.exception(
                "Failed to delete user telemetry: user_id=%s",
                user_id,
            )
            raise
        finally:
            db_query_duration_seconds.labels(
                operation="delete_user_telemetry",
            ).observe(time.perf_counter() - start)

        logger.warning(
            "User telemetry deleted: user_id=%s by=%s "
            "tool_calls=%d sessions=%d outcomes=%d hook_events=%d",
            user_id,
            requester,
            stats.deleted_tool_calls,
            stats.deleted_sessions,
            stats.deleted_outcomes,
            stats.deleted_hook_events,
        )
        return DeleteUserTelemetryResponse(
            deleted_tool_calls=stats.deleted_tool_calls,
            deleted_sessions=stats.deleted_sessions,
            deleted_outcomes=stats.deleted_outcomes,
            deleted_hook_events=stats.deleted_hook_events,
        )
