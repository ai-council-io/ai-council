from __future__ import annotations

import logging
import time

from ai_council_shared.metrics import (
    http_request_duration_seconds,
    http_requests_total,
)
from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

logger = logging.getLogger(__name__)

# Paths to exclude from detailed metrics (high cardinality)
_METRICS_SKIP = {"/metrics", "/health/live", "/health/ready", "/health/startup"}


#: The label for a request that matched no route. A 404 on an arbitrary URL is otherwise a
#: brand-new time series per URL — the same unbounded cardinality this function exists to
#: prevent, arriving from the one direction nobody controls.
_UNMATCHED = "<unmatched>"


def _route_template(request: Request) -> str:
    """The route's declared template, asked of the router rather than guessed from the path.

    The previous version collapsed the segment following one of four hard-coded resource words
    — ``projects``, ``analysis``, ``jobs``, ``entities``. Every parameter behind any other word
    kept its value, so live Prometheus held series like::

        path="/api/v1/projects/{id}/knowledge/a1000000-…::knowledge/changelog/8a19…"

    one per knowledge entry ever opened (AF-291). The list was the defect: it has to be edited
    by whoever adds a route, which is exactly the person who does not know it exists.

    **FastAPI's** router records the matched route on the scope during ``call_next``, and the
    route knows its own template — so the answer is derived from the routing table that already
    exists and cannot drift from it. ``path_format`` is the parameterised form
    (``/items/{item_id}``); ``path`` is the fallback for route classes that do not expose it.

    The attribution matters, and an earlier version of this docstring got it wrong by saying
    "Starlette records…". Measured by session 0d on starlette 1.6.0: the scope holds
    ``app, endpoint, http_version, method, path, path_params, raw_path, root_path, router,
    scheme, type`` — **no ``route`` key at all**. It is FastAPI's ``APIRouter`` that puts it
    there.

    So the declared blind spot: a request served by a mounted NON-FastAPI application — a bare
    Starlette sub-app, ``StaticFiles`` — has no route on its scope and lands in
    :data:`_UNMATCHED`. Its latencies then aggregate into one series and stay there silently:
    the metric is alive and useless. Nothing is mounted that way today (checked), and this is
    written here rather than in a report because the next person to mount one will read this
    function, not that report.
    """
    route = request.scope.get("route")
    template = getattr(route, "path_format", None) or getattr(route, "path", None)
    return str(template) if template else _UNMATCHED


class TelemetryMiddleware(BaseHTTPMiddleware):
    """Middleware for collecting request telemetry.

    Logs processing time, status, and request route.
    Records Prometheus metrics for each request.
    """

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        start_time = time.monotonic()

        response = await call_next(request)

        duration = time.monotonic() - start_time
        duration_ms = duration * 1000
        path = request.url.path

        logger.info(
            "HTTP %s %s -> %d (%.1fms)",
            request.method,
            path,
            response.status_code,
            duration_ms,
        )

        response.headers["X-Response-Time"] = f"{duration_ms:.1f}ms"

        # Record Prometheus metrics (skip health/metrics to reduce noise)
        if path not in _METRICS_SKIP:
            norm_path = _route_template(request)
            http_requests_total.labels(
                method=request.method,
                path=norm_path,
                status=response.status_code,
            ).inc()
            http_request_duration_seconds.labels(
                method=request.method,
                path=norm_path,
            ).observe(duration)

        return response
