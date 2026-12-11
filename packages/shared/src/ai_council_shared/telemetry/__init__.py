"""AI Council shared telemetry package.

- :func:`setup_tracing` — install the process's tracer provider (call once, from ``main()``)
- :func:`instrument_fastapi` — server spans for an HTTP app (call from its factory)
- :mod:`token_estimators` — pluggable token-count estimators
- :mod:`mcp_middleware` — reusable Prometheus + event-dispatch middleware

gRPC calls need no call of their own: ``create_channel`` and ``serve_grpc`` trace every call
(``ai_council_shared.rpc_tracing``).
"""
from __future__ import annotations

from ai_council_shared.telemetry.bootstrap import (
    instrument_fastapi,
    setup_tracing,
)

__all__ = [
    "instrument_fastapi",
    "setup_tracing",
]
