"""gRPC handler classes for telemetry-service.

Each handler owns one cohesive slice of the RPC surface and depends
only on ``TelemetryRepository``. The ``TelemetryServicer`` composes
these handlers to fulfil the ``TelemetryServiceBase`` contract.

Slices:

- :mod:`ingest` — ``RecordMcpToolCallBatch``, ``RecordSessionBoundary``,
  ``RecordClientHookEvent``
- :mod:`outcomes` — ``StoreSessionOutcome``
- :mod:`gdpr` — ``DeleteUserTelemetry``
- :mod:`read_path` — ``ListActiveSessions``, ``GetSessionTimeline`` (stubs
  for the analytics RPCs land in phase 0.E)
"""
from __future__ import annotations

from ai_council_telemetry.grpc_handlers.gdpr import GdprHandler
from ai_council_telemetry.grpc_handlers.ingest import IngestHandler
from ai_council_telemetry.grpc_handlers.outcomes import OutcomesHandler
from ai_council_telemetry.grpc_handlers.read_path import ReadPathHandler

__all__ = [
    "GdprHandler",
    "IngestHandler",
    "OutcomesHandler",
    "ReadPathHandler",
]
