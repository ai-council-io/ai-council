"""GET /analysis/{job_id} must map state-service NOT_FOUND to 404 (M10).

Audit evidence: an unknown job_id returned a raw 500 — the route swallowed
the typed GRPCError(NOT_FOUND) raised by state-service into
"Internal server error".
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.routes.analysis import router
from fastapi import FastAPI
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient, Response


def _make_app(get_job_side_effect: object) -> FastAPI:
    state = MagicMock()
    state.get_job = AsyncMock(side_effect=get_job_side_effect)
    pool = MagicMock()
    pool.state = state
    app = FastAPI()
    app.state.grpc_pool = pool
    app.include_router(router)
    return app


async def _get(app: FastAPI, job_id: str) -> Response:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return await c.get(f"/api/v1/analysis/{job_id}")


@pytest.mark.asyncio
class TestProgress404:
    async def test_unknown_job_returns_404(self) -> None:
        app = _make_app(
            GRPCError(GRPCStatus.NOT_FOUND, "Job not found: nope"),
        )
        resp = await _get(app, "00000000-0000-0000-0000-000000000000")
        assert resp.status_code == 404
        assert "not found" in resp.json()["detail"].lower()

    async def test_other_grpc_errors_are_answered_by_the_one_table(self) -> None:
        app = _make_app(
            GRPCError(GRPCStatus.INTERNAL, "boom"),
        )
        resp = await _get(app, "some-id")
        assert resp.status_code == 500  # INTERNAL is the server's own failure: 500, never a retried 502 (ADR-124)
